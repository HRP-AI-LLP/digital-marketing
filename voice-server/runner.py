"""Runs Academy lesson code on this computer and returns what it printed, any charts it drew, and (for Excel and
VBA) the cells it filled.

Every run happens in a fresh temporary folder that is deleted afterwards, with a time limit and a cleaned-up
environment (no keys or passwords from this computer's environment). Code that tries to delete files, start other
programs or reach the network is refused before it runs: lesson code never needs to.
"""
from __future__ import annotations

import base64
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MAX_OUT = 20000
HERE = Path(__file__).parent


class Unavailable(Exception):
    """The tool for this language isn't installed here."""


class Refused(Exception):
    """The code does something lesson code shouldn't (delete files, run programs, use the network)."""


ALIASES = {"py": "python", "python3": "python", "js": "javascript", "node": "javascript", "c++": "cpp", "c#": "csharp",
           "cs": "csharp", "dotnet": "csharp", ".net": "csharp", "spark": "pyspark", "databricks": "pyspark",
           "mysql": "sql", "postgresql": "sql", "postgres": "sql", "sqlite": "sql", "tsql": "sql", "t-sql": "sql",
           "vb": "vba", "xlsx": "excel"}

DANGER = [r"\bshutil\.rmtree\b", r"\bos\.(remove|unlink|rmdir|removedirs|system|popen|exec\w*|spawn\w*|kill)\b",
          r"\bsubprocess\b", r"\bctypes\b",
          r"\bwinreg\b", r"\bRuntime\.getRuntime\(\)", r"\bProcessBuilder\b", r"\bSystem\.Diagnostics\.Process\b",
          r"\bchild_process\b", r"\bfs\.(rm|unlink|rmdir)", r"\bsystem\s*\(", r"\bremove\s*\(\s*\"/", r"\bKill\s+\"",
          r"\bShell\s*\(", r"\bCreateObject\s*\(\s*\"(WScript|Scripting)", r"\bformat\s+c:", r"\brm\s+-rf\b"]


def _which(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def _excel_ok() -> bool:
    if sys.platform != "win32" or importlib.util.find_spec("win32com") is None:
        return False
    try:
        import winreg

        winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Excel.Application").Close()
        return True
    except OSError:
        return False


_AVAILABLE: dict | None = None


def available() -> dict:
    """Which languages this computer can run (checked once)."""
    global _AVAILABLE
    if _AVAILABLE is None:
        java = _which("java")
        _AVAILABLE = {
            "python": True, "sql": True,
            "javascript": bool(_which("node")), "java": bool(java), "c": bool(_which("gcc")), "cpp": bool(_which("g++")),
            "csharp": bool(_which("dotnet")), "r": bool(_which("Rscript")), "go": bool(_which("go")),
            "pyspark": bool(java) and importlib.util.find_spec("pyspark") is not None,
            "excel": _excel_ok(), "vba": _excel_ok(),
        }
    return _AVAILABLE


LESSON_ENV = HERE / "lesson.env"  # your local model and demo keys for AI lessons (never sent to the studio)


def lesson_env() -> dict:
    """KEY=value lines from lesson.env. A local model (LM Studio / Ollama) is also offered to the OpenAI client."""
    env: dict = {}
    if LESSON_ENV.exists():
        for line in LESSON_ENV.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if re.fullmatch(r"[A-Z][A-Z0-9_]{1,60}", k.strip()) and v.strip():
                    env[k.strip()] = v.strip().strip('"')
    if env.get("LESSON_LLM_BASE_URL"):
        env.setdefault("LESSON_LLM_API_KEY", "local")
        env.setdefault("OPENAI_BASE_URL", env["LESSON_LLM_BASE_URL"]) if not env.get("OPENAI_API_KEY") else None
        env.setdefault("OPENAI_API_KEY", env["LESSON_LLM_API_KEY"])
    return env


def ai_info() -> dict:
    """What AI lessons can use here: names only, never the keys."""
    e = lesson_env()
    return {"local_model": bool(e.get("LESSON_LLM_BASE_URL")), "model": e.get("LESSON_LLM_MODEL") or None,
            "keys": sorted(k for k in e if k.endswith(("_API_KEY", "_TOKEN")) and k != "LESSON_LLM_API_KEY"
                           and e[k] != e.get("LESSON_LLM_API_KEY"))}


def _env(tmp: Path) -> dict:
    keep = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "JAVA_HOME", "DOTNET_ROOT",
                                       "PROGRAMFILES", "PROGRAMFILES(X86)", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")
            if k in os.environ}
    return {**keep, "TEMP": str(tmp), "TMP": str(tmp), "HOME": str(tmp), "USERPROFILE": str(tmp), "MPLBACKEND": "Agg",
            "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONPATH": str(HERE / "sitecustom"),
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1", "HF_HOME": str(HERE / ".hf-cache"),
            **lesson_env()}


def _exec(cmd: list[str], tmp: Path, stdin: str, timeout: int) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, cwd=tmp, env=_env(tmp), input=stdin, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return 124, out, f"Stopped after {timeout} seconds (the program took too long or waited for input)."
    except FileNotFoundError as e:
        raise Unavailable(f"{cmd[0]} isn't installed on this computer.") from e


def run(language: str, code: str, setup: str = "", stdin: str = "", timeout: int = 40) -> dict:
    lang = ALIASES.get(language.strip().lower(), language.strip().lower())
    if lang not in available():
        raise Unavailable(f"Running {language} isn't supported.")
    if not available()[lang]:
        raise Unavailable(f"{language} isn't installed on this computer (needed: "
                          + {"javascript": "Node.js", "java": "a JDK (Java 17+)", "c": "gcc (MinGW)", "cpp": "g++ (MinGW)",
                             "csharp": ".NET SDK", "r": "R", "go": "Go", "pyspark": "Java and the pyspark package",
                             "excel": "Microsoft Excel and pywin32", "vba": "Microsoft Excel and pywin32"}.get(lang, lang) + ").")
    for pat in DANGER:
        if re.search(pat, code, re.I):
            raise Refused("Not run for safety: the code deletes files, starts other programs or uses the network, "
                          "which lesson code shouldn't do.")
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="hrp-lesson-"))
    try:
        if lang in ("excel", "vba"):
            res = _excel(lang, code, setup, timeout)
        else:
            code_, out, err = _run_lang(lang, code, tmp, stdin, timeout)
            res = {"ok": code_ == 0, "exit_code": code_, "stdout": _redact(out)[-MAX_OUT:],
                   "stderr": _redact(_clean_err(err, tmp))[-MAX_OUT:]}
            imgs = []
            for p in sorted(tmp.glob("*.png"))[:3]:
                if p.stat().st_size <= 2_000_000:
                    imgs.append(base64.b64encode(p.read_bytes()).decode())
            res["images"] = imgs
        res["seconds"] = round(time.time() - t0, 2)
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _clean_err(err: str, tmp: Path) -> str:
    return err.replace(str(tmp) + os.sep, "").replace(str(tmp), ".")


def _run_lang(lang: str, code: str, tmp: Path, stdin: str, timeout: int) -> tuple[int, str, str]:
    py = sys.executable
    if lang == "python":
        (tmp / "main.py").write_text(code, encoding="utf-8")
        return _exec([py, "main.py"], tmp, stdin, timeout)
    if lang == "pyspark":
        pre = ("from pyspark.sql import SparkSession\nspark = SparkSession.builder.master('local[2]')"
               ".appName('lesson').config('spark.ui.enabled','false').getOrCreate()\nspark.sparkContext.setLogLevel('ERROR')\n")
        (tmp / "main.py").write_text(pre + code, encoding="utf-8")
        return _exec([py, "main.py"], tmp, stdin, max(timeout, 90))
    if lang == "sql":
        (tmp / "lesson.sql").write_text(code, encoding="utf-8")
        (tmp / "run_sql.py").write_text(_SQL_RUNNER, encoding="utf-8")
        return _exec([py, "run_sql.py"], tmp, stdin, timeout)
    if lang == "javascript":
        (tmp / "main.js").write_text(code, encoding="utf-8")
        return _exec([_which("node") or "node", "main.js"], tmp, stdin, timeout)
    if lang == "java":
        m = re.search(r"public\s+(?:final\s+)?class\s+(\w+)", code)
        name = (m.group(1) if m else "Main") + ".java"
        (tmp / name).write_text(code, encoding="utf-8")
        return _exec([_which("java") or "java", name], tmp, stdin, max(timeout, 60))
    if lang in ("c", "cpp"):
        src = tmp / ("main.c" if lang == "c" else "main.cpp")
        src.write_text(code, encoding="utf-8")
        exe = tmp / ("app.exe" if sys.platform == "win32" else "app")
        rc, out, err = _exec([_which("gcc" if lang == "c" else "g++") or "gcc", src.name, "-O1", "-o", exe.name], tmp, "", 60)
        if rc != 0:
            return rc, out, err
        return _exec([str(exe)], tmp, stdin, timeout)
    if lang == "csharp":
        rc, out, err = _exec([_which("dotnet") or "dotnet", "new", "console", "-o", "app", "--force"], tmp, "", 120)
        if rc != 0:
            return rc, out, err
        (tmp / "app" / "Program.cs").write_text(code, encoding="utf-8")
        return _exec([_which("dotnet") or "dotnet", "run", "--project", "app"], tmp, stdin, max(timeout, 120))
    if lang == "r":
        (tmp / "main.R").write_text(code, encoding="utf-8")
        return _exec([_which("Rscript") or "Rscript", "main.R"], tmp, stdin, timeout)
    if lang == "go":
        (tmp / "main.go").write_text(code, encoding="utf-8")
        return _exec([_which("go") or "go", "run", "main.go"], tmp, stdin, max(timeout, 90))
    raise Unavailable(f"Running {lang} isn't supported.")


def _redact(text: str) -> str:
    """Never let a key from lesson.env appear in the output shown in a video."""
    for k, v in lesson_env().items():
        if len(v) >= 8 and k.endswith(("_KEY", "_TOKEN")):
            text = text.replace(v, "•••")
    return text


_SQL_RUNNER = r'''
import sqlite3, sys
db = sqlite3.connect(":memory:")
sql = open("lesson.sql", encoding="utf-8").read()
stmts, buf = [], ""
for line in sql.splitlines(True):
    buf += line
    if sqlite3.complete_statement(buf):
        stmts.append(buf.strip()); buf = ""
if buf.strip():
    stmts.append(buf.strip())
for s in stmts:
    cur = db.execute(s)
    if cur.description:
        cols = [d[0] for d in cur.description]
        rows = [[("NULL" if v is None else str(v)) for v in r] for r in cur.fetchall()]
        w = [max(len(c), *(len(r[i]) for r in rows)) if rows else len(c) for i, c in enumerate(cols)]
        line = "+" + "+".join("-" * (x + 2) for x in w) + "+"
        print(line); print("| " + " | ".join(c.ljust(w[i]) for i, c in enumerate(cols)) + " |"); print(line)
        for r in rows:
            print("| " + " | ".join(v.ljust(w[i]) for i, v in enumerate(r)) + " |")
        print(line); print(f"({len(rows)} row{'s' if len(rows) != 1 else ''})")
    elif cur.rowcount and cur.rowcount > 0 and s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE"):
        print(f"{s.split()[0].upper()}: {cur.rowcount} row{'s' if cur.rowcount != 1 else ''}")
db.commit()
'''


def _cells(text: str) -> list[tuple[str, str]]:
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"\s*([A-Z]{1,2}\d{1,4})\s*[:=]\s?(.*)$", line)
        if m:
            out.append((m.group(1), m.group(2).strip()))
    return out


def _excel(lang: str, code: str, setup: str, timeout: int) -> dict:
    """Excel through Excel itself (COM): fill the cells or add the macro and run it, then read the sheet back."""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    xl = wb = None
    try:
        xl = win32com.client.DispatchEx("Excel.Application")
        xl.Visible = False
        xl.DisplayAlerts = False
        wb = xl.Workbooks.Add()
        ws = wb.Worksheets(1)
        for ref, val in _cells(setup) + (_cells(code) if lang == "excel" else []):
            if val.startswith("="):
                ws.Range(ref).Formula = val
            else:
                ws.Range(ref).Value = val
        out = ""
        if lang == "vba":
            try:
                mod = wb.VBProject.VBComponents.Add(1)
            except Exception as e:  # noqa: BLE001
                raise Unavailable("Excel blocks macros from being added. In Excel: File → Options → Trust Center → "
                                  "Trust Center Settings → Macro Settings → tick 'Trust access to the VBA project "
                                  "object model'.") from e
            mod.CodeModule.AddFromString(code)
            subs = re.findall(r"^\s*(?:Public\s+|Private\s+)?Sub\s+(\w+)\s*\(\s*\)", code, re.I | re.M)
            if not subs:
                return {"ok": False, "stdout": "", "stderr": "No Sub without arguments to run.", "grid": _read(ws)}
            try:
                xl.Run(subs[-1] if "main" not in [s.lower() for s in subs] else next(s for s in subs if s.lower() == "main"))
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "stdout": "", "stderr": f"Run-time error: {getattr(e, 'excepinfo', None) or e}",
                        "grid": _read(ws)}
        ws.Calculate()
        return {"ok": True, "stdout": out, "stderr": "", "grid": _read(ws), "images": []}
    finally:
        try:
            if wb is not None:
                wb.Close(SaveChanges=False)
            if xl is not None:
                xl.Quit()
        finally:
            pythoncom.CoUninitialize()


def _read(ws) -> list[list]:
    used = ws.UsedRange
    vals = used.Value
    if vals is None:
        return []
    if not isinstance(vals, tuple):
        vals = ((vals,),)
    r0, c0 = used.Row, used.Column
    grid = [[""] * (c0 - 1 + len(vals[0])) for _ in range(r0 - 1)]
    for row in vals[:30]:
        grid.append([""] * (c0 - 1) + [_fmt(v) for v in row[:12]])
    return grid


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else f"{v:,.2f}".rstrip("0").rstrip(".")
    return str(v)
