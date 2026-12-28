"""分步分析测试用的模拟模型回复。"""

import copy
import json
import re

from sample import FILE, SAMPLE, c

from bizflow import prompts


def understanding(essence="保证采购需求真实合理并按需到货"):
    return {"understanding": {
        "summary": "各部门提出采购需求，经审批后由采购专员下单，仓库验收入库。",
        "object": c("采购需求"), "essence": c(essence), "value": c("控制采购成本"), "boundary": c("物资采购"),
        "participants": [c("申请人提出需求")], "decisions": [c("是否批准采购")],
        "lifecycle": [c("需求 → 订单 → 入库")], "terms": [c("比价：比较多家报价")], "materials": [c("管理办法规定流程")],
    }}


def skeleton():
    stages = copy.deepcopy(SAMPLE["stages"])
    for s, outline in zip(stages, (["提交采购申请", "审批申请"], ["询价比价", "下达订单"], ["到货验收", "办理入库"])):
        s["outline"] = outline
        s["refs"] = [f"{FILE}#第2页"]
    return {"process": copy.deepcopy(SAMPLE["process"]), "roles": copy.deepcopy(SAMPLE["roles"]), "stages": stages}


def a(id, name, role, subs=(), **kw):
    return {"id": id, "name": c(name), "role": role, "description": name + "的具体工作",
            "sub_activities": list(subs), **kw}


def r(f, t, type="sequence", condition=""):
    return {"from": f, "to": t, "type": type, "condition": condition, "status": "fact", "sources": [f"{FILE}#第1页"]}


STAGES = {
    "S1": {"activities": [a("010", "提交采购申请", "R2", deliverables=["采购申请单"]),
                          a("020", "审批申请", "R1", kind="decision")],
           "relations": [r("010", "020"), r("020", "010", "rework", "退回修改")]},
    "S2": {"activities": [a("030", "采购准备", "R3", [a("030.1", "询价比价", "R3", deliverables=["比价表"]),
                                                    a("030.2", "预算审核", "R4")], sub_mode="parallel"),
                          a("040", "下达订单", "R3", [a("040.1", "签订合同", "R3"), a("040.2", "发送订单", "R3")],
                            deliverables=["采购订单"])],
           "relations": [r("030", "040"), r("040.1", "040.2")],
           "rules": [c("所有采购须先申请后下单")]},
    "S3": {"activities": [a("050", "到货验收", "R5"), a("060", "办理入库", "R5", deliverables=["入库单"])],
           "relations": [r("050", "060")]},
}


class Model:
    def __init__(self):
        self.calls = []
        self.omissions = [{"content": c("入库后通知申请人", page=2), "stage": "S3", "suggestion": "增加通知活动"}]
        self.intents = {}

    def __call__(self, body):
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        self.calls.append((system, user))
        fix = {"summary": "已按要求调整"} if "现在请根据用户的要求修正" in system else {}
        if system.startswith(prompts.UNDERSTAND_SYSTEM):
            return dict(understanding("以合理成本及时获得合格物资" if fix else "保证采购需求真实合理并按需到货"), **fix)
        if system.startswith(prompts.SKELETON_SYSTEM):
            sk = skeleton()
            if fix and "合并" in user:
                sk["stages"] = sk["stages"][:2]
                sk["stages"][1]["name"] = c("采购与验收")
            return dict(sk, **fix)
        if system.startswith(prompts.STAGE_SYSTEM):
            sid = re.search(r'本阶段：\n\{"id": "(S\d)"', user).group(1)
            part = copy.deepcopy(STAGES[sid])
            if fix and "遗漏" in user:
                part["activities"].append(a("070", "通知申请人", "R5"))
                part["relations"].append(r("060", "070"))
            elif fix:
                part["activities"][0]["description"] = "重新理解后的工作内容"
            return dict(part, **fix)
        if system == prompts.ASSEMBLE_SYSTEM:
            ids = re.findall(r"(?m)^  (\S+) ", user.split("关系：")[0])
            first, last = ids[0], ids[-1]
            rels = [r("020", "030", "branch", "通过")]
            if "050" in ids:
                rels.append(r("040", "050"))
            return {"start": {"name": c("采购需求"), "to": [first]}, "ends": [{"name": c("结束"), "from": [last]}],
                    "relations": rels, "cases": [{"name": "常规采购", "origin": "source", "path": ["START", first, "END"],
                                                  "expected": c("物资入库")}],
                    "questions": [SAMPLE["questions"][0]]}
        if system == prompts.COVERAGE_SYSTEM:
            return {"checked": 12, "omissions": self.omissions}
        if system == prompts.REFINE_SYSTEM:
            aid = re.search(r'要拆细的活动：\n\{"id": "([^"]+)"', user).group(1)
            return {"summary": "依据原文拆成两步", "sub_mode": "sequence",
                    "sub_activities": [a(f"{aid}.1", "核对数量", "R5"), a(f"{aid}.2", "检查质量", "R5")],
                    "relations": [r(f"{aid}.1", f"{aid}.2")]}
        if system == prompts.INTENT_SYSTEM:
            text = user.rsplit("用户回复：", 1)[1]
            return self.intents.get(text, {"action": "understanding", "instruction": text})
        if system == prompts.ANSWER_SYSTEM:
            return {"answer": "因为管理办法第1页有规定。"}
        if system.startswith(prompts.REVISE_SYSTEM):
            d = json.loads(user.split("当前流程定义：\n", 1)[1].split("\n\n本次新增的人工确认：", 1)[0])
            d["questions"] = []
            d["summary"] = "已回答待确认问题"
            return d
        if system == prompts.REPAIR_SYSTEM:
            return json.loads(user.split("流程定义：\n", 1)[1])
        raise AssertionError(system[:80])
