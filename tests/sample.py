"""测试用的虚构采购流程。"""

import copy

FILE = "采购管理办法.pdf"


def c(text, status="fact", page=1, **kw):
    return {"text": text, "status": status, "sources": [{"file": FILE, "location": f"第{page}页"}], **kw}


def act(id, name, role, stage, kind="task", deliverables=(), page=1):
    return {"id": id, "name": c(name, page=page), "kind": kind, "stage": stage, "role": role,
            "description": c(name + "的具体工作", page=page), "inputs": [], "outputs": [],
            "deliverables": [c(x, page=page) for x in deliverables]}


def rel(i, a, b, type="sequence", condition="", status="fact", page=2):
    return {"id": f"F{i:02d}", "from": a, "to": b, "type": type, "condition": condition, "status": status,
            "sources": [{"file": FILE, "location": f"第{page}页"}]}


SAMPLE = {
    "process": {
        "name": c("采购申请与验收流程"),
        "purpose": c("规范采购申请、审批、下单和验收"),
        "scope": c("公司各部门的物资采购"),
        "start": c("部门提出采购需求"),
        "end": c("物资验收入库"),
        "inputs": [c("采购需求")],
        "outputs": [c("验收入库的物资")],
        "split_suggestion": None,
    },
    "roles": [
        {"id": "R1", "name": "部门负责人", "responsibilities": [c("审批采购申请")]},
        {"id": "R2", "name": "申请人", "responsibilities": [c("提出采购申请")]},
        {"id": "R3", "name": "采购专员", "responsibilities": [c("询价并下单")]},
        {"id": "R4", "name": "财务", "responsibilities": [c("审核预算")]},
        {"id": "R5", "name": "仓库", "responsibilities": [c("验收入库")]},
    ],
    "stages": [
        {"id": "S1", "name": c("申请审批"), "goal": c("确认采购需求合理", "inference"), "inputs": [c("采购需求")],
         "outputs": [c("审批通过的申请")], "exit_criteria": [c("部门负责人审批通过")]},
        {"id": "S2", "name": c("采购执行"), "goal": c("完成下单", page=2), "inputs": [c("审批通过的申请", page=2)],
         "outputs": [c("采购订单", page=2)], "exit_criteria": [c("订单下达", page=2)]},
        {"id": "S3", "name": c("验收入库"), "goal": c("确认物资合格", page=2), "inputs": [c("到货物资", page=2)],
         "outputs": [c("入库单", page=2)], "exit_criteria": [c("验收合格标准", "missing", page=2)]},
    ],
    "activities": [
        {"id": "START", "name": c("采购需求"), "kind": "start"},
        act("010", "提交采购申请", "R2", "S1", deliverables=["采购申请单"]),
        act("020", "审批申请", "R1", "S1", kind="decision"),
        act("030-1", "询价比价", "R3", "S2", deliverables=["比价表"], page=2),
        act("030-2", "预算审核", "R4", "S2", page=2),
        act("040", "下达订单", "R3", "S2", deliverables=["采购订单"], page=2),
        act("050", "到货验收", "R5", "S3", kind="decision", page=2),
        act("060", "办理入库", "R5", "S3", deliverables=["入库单"], page=2),
        {"id": "EXT1", "name": c("退换货流程", page=2), "kind": "external"},
        {"id": "END", "name": c("结束", page=2), "kind": "end"},
    ],
    "groups": [{"id": "G1", "name": c("采购准备", page=2), "mode": "parallel", "members": ["030-1", "030-2"]}],
    "relations": [
        rel(1, "START", "010"),
        rel(2, "010", "020"),
        rel(3, "020", "G1", "branch", "通过"),
        rel(4, "020", "010", "rework", "退回修改"),
        rel(5, "G1", "040", "join"),
        rel(6, "040", "050", status="inference"),
        rel(7, "050", "060", "branch", "合格"),
        rel(8, "050", "EXT1", "call", "不合格"),
        rel(9, "060", "END"),
    ],
    "rules": [c("所有采购须先申请后下单")],
    "variants": [{"condition": "紧急采购", "requirement": c("可先下单后补申请", page=2), "activities": ["040"]}],
    "conflicts": [],
    "cases": [{"name": "常规采购", "origin": "source", "path": ["START", "010", "020", "G1", "040", "050", "060", "END"],
               "expected": c("物资入库", page=2)}],
    "questions": [
        {"id": "Q01", "topic": "验收标准", "question": "到货验收的合格标准由谁确定？", "impact": "skeleton",
         "status": "missing", "sources": [{"file": FILE, "location": "第2页"}], "current": "暂未设定标准"},
        {"id": "Q02", "topic": "格式", "question": "申请单用什么格式？", "impact": "detail",
         "status": "missing", "sources": [{"file": FILE, "location": "第1页"}], "current": "未处理"},
    ],
}

SOURCES = [{"file": FILE, "kind": "pdf", "units": 2, "locations": ["第1页", "第2页"]}]


def sample():
    return copy.deepcopy(SAMPLE)
