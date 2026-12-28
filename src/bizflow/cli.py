"""命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .analyze import _fmt, analyze, now, revise
from .chat import SESSION, open_session, run_chat
from .ingest import Segment, load_corpus
from .llm import LLMClient, LLMConfig, LLMError
from .model import MAX_QUESTIONS, normalize
from .pipeline import run as run_pipeline, select_segments
from .output import ACCEPTANCE, FILES, check_consistency, list_versions, load_definition, write_outputs
from .validate import Report, replay, validate


_shown = 0


def _progress(msg: str | None) -> None:
    global _shown
    if msg is None:
        if _shown:
            sys.stderr.write("\r" + " " * _shown + "\r")
            sys.stderr.flush()
            _shown = 0
        return
    width = len(msg) * 2
    sys.stderr.write("\r" + msg + " " * max(0, _shown - width))
    sys.stderr.flush()
    _shown = width


def _log(msg: str) -> None:
    _progress(None)
    print(msg, file=sys.stderr, flush=True)


def _client() -> LLMClient:
    client = LLMClient(LLMConfig.from_env())
    client.log = _log
    if sys.stderr.isatty():
        client.progress = _progress
    return client


def _summary(d: dict, out: Path, rep: Report) -> None:
    print(f"\n{d['process']['name']['text']}（第 {d['meta'].get('version', 1)} 版）")
    print("阶段：" + " → ".join(s["name"]["text"] for s in d["stages"]))
    print(f"输出目录：{out.resolve()}")
    for name in list(FILES.values()) + [ACCEPTANCE]:
        print(f"  {name}")
    print(f"检验：{len(rep.errors)} 个错误，{len(rep.warnings)} 个提醒，详见 {FILES['report']}")
    _print_questions(d)


def _print_questions(d: dict) -> None:
    if not d["questions"]:
        print("\n当前没有待确认问题。")
        return
    print("\n待确认问题：")
    for q in d["questions"]:
        print(f"  {q['id']} [{q['topic']}] {q['question']}")


def cmd_analyze(args) -> int:
    src = Path(args.input)
    out = Path(args.output) if args.output else Path("bizflow-output") / src.resolve().name
    if (out / FILES["definition"]).exists() and not args.force:
        print(f"{out} 中已有流程定义。如需重新分析请加 --force，或用 revise 修订。", file=sys.stderr)
        return 2
    client = _client()
    corpus = load_corpus(src, exclude=out)
    _log(f"读取了 {len(corpus.documents)} 个文件")
    for w in corpus.warnings:
        _log(w)
    run = analyze if args.quick else run_pipeline
    d = run(client, corpus, log=_log, max_images=args.max_images, max_questions=args.max_questions,
            hint=args.hint or "")
    if args.force and (out / "versions").exists():
        prev = list_versions(out)
        d["meta"]["version"] = max((int(m.get("version", 0)) for m in prev), default=0) + 1
    rep = write_outputs(d, out)
    _summary(d, out, rep)
    return 0


def cmd_chat(args) -> int:
    src = Path(args.input)
    out = Path(args.output) if args.output else Path("bizflow-output") / src.resolve().name
    if not src.is_dir() and not (out / SESSION).exists():
        raise FileNotFoundError(f"资料目录不存在：{src}")
    client = _client()
    s = open_session(client, src, out, log=_log, author=args.author, max_images=args.max_images,
                     max_questions=args.max_questions, hint=args.hint or "", restart=args.restart)
    return run_chat(s) if s else 0


def _revise_material(out: Path, d: dict, reply: str) -> str:
    if (out / SESSION).exists():
        segs = [Segment(**x) for x in json.loads((out / SESSION).read_text(encoding="utf-8"))["draft"]["segments"]]
        return _fmt(select_segments(segs, [], reply))
    src = d["meta"].get("source_dir")
    if not src or not Path(src).is_dir():
        return ""
    try:
        corpus = load_corpus(Path(src), exclude=out)
    except (FileNotFoundError, ValueError):
        return ""
    return _fmt(select_segments(corpus.segments, [], reply))


def _read_reply(args, d: dict) -> str:
    if args.reply:
        return "\n".join(args.reply)
    if args.file:
        return Path(args.file).read_text(encoding="utf-8")
    _print_questions(d)
    print("\n请输入答复（可多行，按 Q01: …… 的格式）。输入空行后按回车结束：")
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if not line.strip():
            if lines:
                break
            return ""
        lines.append(line)
    return "\n".join(lines)


def cmd_revise(args) -> int:
    out = Path(args.output)
    d = load_definition(out)
    client = _client()
    interactive = not args.reply and not args.file
    while True:
        reply = _read_reply(args, d)
        if not reply.strip():
            return 0
        d = revise(client, d, reply, log=_log, author=args.author, max_questions=args.max_questions,
                   material=_revise_material(out, d, reply))
        rep = write_outputs(d, out)
        _summary(d, out, rep)
        if not interactive:
            return 0


def cmd_render(args) -> int:
    out = Path(args.output)
    d = normalize(load_definition(out))
    rep = write_outputs(d, out)
    _summary(d, out, rep)
    return 1 if rep.errors else 0


def cmd_check(args) -> int:
    out = Path(args.output)
    d = load_definition(out)
    rep = validate(d)
    check_consistency(d, (out / FILES["drawio"]).read_text(encoding="utf-8"),
                      (out / FILES["doc"]).read_text(encoding="utf-8"), rep)
    for i in rep.issues:
        print(f"[{'错误' if i.level == 'error' else '提醒'}] {i.message}")
    print(f"共 {len(rep.errors)} 个错误，{len(rep.warnings)} 个提醒")
    return 1 if rep.errors else 0


def cmd_replay(args) -> int:
    d = load_definition(Path(args.output))
    cases = d["cases"]
    if args.path:
        cases = [{"name": "手动回放", "origin": "source", "path": [p.strip() for p in args.path.split(",") if p.strip()]}]
    ok = True
    for c in cases:
        r = replay(d, c)
        ok &= r["passed"]
        print(f"{'通过' if r['passed'] else '失败'}：{r['name']}" + ("" if r["passed"] else "（" + "；".join(r["problems"]) + "）"))
    return 0 if ok else 1


def cmd_history(args) -> int:
    for m in list_versions(Path(args.output)):
        print(f"v{int(m.get('version', 0)):03d}  {m.get('created_at', '')}  {m.get('change', '')}")
    return 0


def cmd_restore(args) -> int:
    out = Path(args.output)
    cur = load_definition(out)
    old = load_definition(out, args.version)
    old["meta"] = dict(old["meta"], version=int(cur["meta"].get("version", 1)) + 1, created_at=now(),
                       change=f"恢复自第 {args.version} 版")
    rep = write_outputs(old, out)
    _summary(old, out, rep)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bizflow", description="根据业务资料自动生成业务流定义、文档和流程图")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("chat", help="以终端会话讨论、确认并交付业务流资料包")
    c.add_argument("input", help="资料目录")
    c.add_argument("-o", "--output", help="输出目录，默认 bizflow-output/<资料目录名>")
    c.add_argument("--hint", help="给模型的补充说明，例如关注的业务范围")
    c.add_argument("--author", default="用户", help="确认人")
    c.add_argument("--max-images", type=int, default=12, help="最多识别的图片数量")
    c.add_argument("--max-questions", type=int, default=MAX_QUESTIONS, help="待确认问题上限")
    c.add_argument("--restart", action="store_true", help="放弃已有会话，从头开始")
    c.set_defaults(func=cmd_chat)

    a = sub.add_parser("analyze", help="分析资料目录并生成业务流")
    a.add_argument("input", help="资料目录")
    a.add_argument("-o", "--output", help="输出目录，默认 bizflow-output/<资料目录名>")
    a.add_argument("--hint", help="给模型的补充说明，例如关注的业务范围")
    a.add_argument("--max-images", type=int, default=12, help="最多识别的图片数量")
    a.add_argument("--max-questions", type=int, default=MAX_QUESTIONS, help="待确认问题上限")
    a.add_argument("--force", action="store_true", help="输出目录已有结果时仍重新分析")
    a.add_argument("--quick", action="store_true", help="一次调用直接生成，跳过业务理解步骤")
    a.set_defaults(func=cmd_analyze)

    r = sub.add_parser("revise", help="根据答复修订流程，生成新版本")
    r.add_argument("output", help="输出目录")
    r.add_argument("-r", "--reply", action="append", help="答复内容，可重复，例如 -r 'Q01: 是的'")
    r.add_argument("-f", "--file", help="包含答复的文本文件")
    r.add_argument("--author", default="用户", help="确认人")
    r.add_argument("--max-questions", type=int, default=MAX_QUESTIONS, help="待确认问题上限")
    r.set_defaults(func=cmd_revise)

    for name, func, help_ in (("render", cmd_render, "按当前流程定义重新生成文档和流程图"),
                              ("check", cmd_check, "检查流程定义和图文一致性"),
                              ("history", cmd_history, "列出版本历史")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("output", help="输出目录")
        s.set_defaults(func=func)

    rp = sub.add_parser("replay", help="回放案例路径")
    rp.add_argument("output", help="输出目录")
    rp.add_argument("--path", help="手动指定路径，用逗号分隔节点编号")
    rp.set_defaults(func=cmd_replay)

    rs = sub.add_parser("restore", help="把历史版本恢复为新版本")
    rs.add_argument("output", help="输出目录")
    rs.add_argument("version", type=int, help="要恢复的版本号")
    rs.set_defaults(func=cmd_restore)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (LLMError, FileNotFoundError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
