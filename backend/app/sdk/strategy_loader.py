"""Discovers strategy plugins: every ``strategies/*.py`` file defining a ``BaseStrategy`` subclass."""
from __future__ import annotations

import importlib.util
import inspect
import re
from pathlib import Path

from backend.app.sdk.base_strategy import BaseStrategy

DEFAULT_DIR = Path(__file__).resolve().parents[3] / "strategies"
MAX_SOURCE_BYTES = 100_000


class StrategyRegistry:
    def __init__(self, directory: Path | str = DEFAULT_DIR):
        self.directory = Path(directory)
        self.strategies: dict[str, type[BaseStrategy]] = {}
        self.errors: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        """Re-import every strategy file so edits take effect without restarting the server."""
        self.strategies, self.errors = {}, {}
        for path in sorted(self.directory.glob("*.py")) if self.directory.is_dir() else []:
            if path.name.startswith("_"):
                continue
            try:
                spec = importlib.util.spec_from_file_location(f"vb_strategy_{path.stem}", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                found = [c for _, c in inspect.getmembers(module, inspect.isclass)
                         if issubclass(c, BaseStrategy) and c is not BaseStrategy and c.__module__ == module.__name__]
                if not found:
                    raise ValueError("No BaseStrategy subclass found")
                self.strategies[path.stem] = found[0]
            except Exception as exc:  # a broken file must not hide the working ones
                self.errors[path.stem] = f"{type(exc).__name__}: {exc}"

    def import_source(self, filename, source, overwrite=False) -> dict:
        """Save an uploaded strategy file into the strategies folder and load it.

        The file is real Python that runs on this machine, so it is only kept if it compiles and
        defines a strategy. A failed import leaves the folder as it was.
        """
        if not isinstance(filename, str) or not isinstance(source, str):
            raise ValueError("Send a filename and the file's text")
        stem = re.sub(r"[^a-z0-9_]+", "_", filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower().removesuffix(".py")).strip("_")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", stem):
            raise ValueError("Name the file with letters, numbers and underscores, starting with a letter")
        if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise ValueError("Strategy files are limited to 100 KB")
        try:
            compile(source, f"{stem}.py", "exec")
        except SyntaxError as exc:
            raise ValueError(f"Line {exc.lineno}: {exc.msg}") from exc
        target = self.directory / f"{stem}.py"
        previous = target.read_text(encoding="utf-8") if target.exists() else None
        if previous is not None and not overwrite:
            raise ValueError(f"{stem}.py already exists. Import it again and choose to replace it.")
        self.directory.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
        self.reload()
        if stem not in self.strategies:
            problem = self.errors.get(stem, "No strategy found")
            if previous is None:
                target.unlink()
            else:
                target.write_text(previous, encoding="utf-8")
            self.reload()
            raise ValueError(f"Could not load {stem}.py. {problem}")
        return {**self.describe(), "imported": stem}

    def create(self, strategy_id: str, params: dict | None = None) -> BaseStrategy:
        if strategy_id not in self.strategies:
            raise ValueError("Unknown strategy")
        return self.strategies[strategy_id](**(params or {}))

    def source(self, strategy_id: str) -> str:
        if strategy_id not in self.strategies:
            raise ValueError("Unknown strategy")
        return (self.directory / f"{strategy_id}.py").read_text(encoding="utf-8")

    def describe(self) -> dict:
        items = [{"id": key, "name": cls.name, "description": cls.description, "file": f"strategies/{key}.py",
                  "warmup": cls.warmup,
                  "params": [{"key": k, "label": s.label or k, "default": s.default, "min": s.min,
                              "max": s.max, "step": s.step} for k, s in cls.params.items()]}
                 for key, cls in self.strategies.items()]
        return {"strategies": items, "errors": [{"id": k, "error": v} for k, v in self.errors.items()]}
