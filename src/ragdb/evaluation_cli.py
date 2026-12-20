"""Reproducible retrieval evaluation without changing the user's library."""

from importlib.resources import files
import json
from pathlib import Path
import sqlite3
import tempfile

import typer

from ragdb.application.evaluation import benchmark, evaluate_existing
from ragdb.domain.errors import RagdbError


app = typer.Typer(help="运行检索质量评估并导出JSON报告。", no_args_is_help=True)


@app.command("run")
def run(ctx: typer.Context, output: Path, dataset: Path | None = None,
        collection: str | None = None, offline: bool = False,
        k: int = typer.Option(3, min=1), min_recall: float = typer.Option(.8, min=0, max=1),
        min_mrr: float = typer.Option(.75, min=0, max=1)):
    """默认在临时库评估内置资料；--collection 只查询指定现有集合。"""
    if output.exists():
        raise typer.BadParameter("报告已存在，请指定新的输出文件。")
    if collection is not None and (not collection.strip() or dataset is None or offline):
        raise typer.BadParameter("现有集合评估需要 --dataset，且不能使用 --offline。")
    from ragdb.cli import _cli_settings, _require_verified_account

    try:
        settings = _cli_settings(ctx.find_root().obj["config_path"])
        if collection is not None:
            settings = _require_verified_account(ctx, settings)
        source = dataset if dataset else files("ragdb").joinpath("evaluation_data/benchmark.json")
        data = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("评估集必须是包含 queries 的 JSON 对象。")
        if collection is not None:
            report = evaluate_existing(data, settings, collection, k=k, min_recall=min_recall, min_mrr=min_mrr)
        else:
            with tempfile.TemporaryDirectory(prefix="ragdb-evaluation-") as directory:
                report = benchmark(data, settings, Path(directory), offline=offline,
                                   k=k, min_recall=min_recall, min_mrr=min_mrr)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
    except (RagdbError, sqlite3.Error, OSError, KeyError, ValueError, TypeError, RuntimeError) as error:
        typer.echo(f"评估失败：{error}", err=True)
        raise typer.Exit(2) from error
    failures = report.get("import_failures", {})
    if failures:
        typer.echo(f"有 {sum(failures.values())} 份评估资料导入失败，详情见报告中的 imports。", err=True)
        if failures.get("EmbeddingConnectionError"):
            typer.echo("请先在模型设置中测试嵌入模型连接，并确认模型已安装或服务可用。", err=True)
    typer.echo(json.dumps({"passed": report["passed"], "metrics": report["metrics"], "report": str(output)}, ensure_ascii=False))
    if not report["passed"]:
        raise typer.Exit(1)
