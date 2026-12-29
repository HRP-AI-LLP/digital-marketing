"""Live coding scenes: the code is typed in a real-looking IDE while the teacher explains it, then run, and the
real output appears. Rendered frame by frame through the window.__seek contract (media_render.capture_frames).

A live block (from the lesson script):
    {"ide": "vscode | jupyter | databricks | excel | vba | terminal", "language": "python", "file": "main.py",
     "steps": [{"say": "...", "type": "code to type"}, {"say": "...", "highlight": [3, 4], "note": "..."},
               {"say": "...", "run": true}],
     "result": {"ok": true, "stdout": "...", "stderr": "", "images": ["<png base64>"], "grid": [[...]]}}

The layout follows the IDE: VS Code (editor, file tab, terminal panel), a Jupyter or Databricks notebook (a cell
with its output below), Excel (formula bar and grid; code lines like "B2: =SUM(A2:A6)") or the VBA editor
(code, then the sheet it filled). Captions show what the teacher is saying, a callout points at the line being
explained, and a successful run gets a small celebration.
"""
from __future__ import annotations

import html as _html
import json
import re

from app.services.media_templates.lesson import FONT, MONO, highlight

IDES = ("vscode", "jupyter", "databricks", "excel", "vba", "terminal")
# Files and commands that are shown, not run: configuration, infrastructure, cloud CLIs and security tools. Their
# terminal shows the block's "command" and its expected output (a demo).
SHOWN_ONLY = {"yaml", "dockerfile", "terraform", "hcl", "json", "bash", "powershell", "kql", "ini", "toml", "nginx",
              "awscli", "azcli", "gcloud", "kubectl", "helm", "ansible", "githubactions", "bicep", "jenkinsfile"}
RUN_CMD = {"python": "python {file}", "javascript": "node {file}", "java": "java {file}", "c": "gcc {file} -o app && ./app",
           "cpp": "g++ {file} -o app && ./app", "csharp": "dotnet run", "sql": "sqlite3 lesson.db < {file}",
           "pyspark": "spark-submit {file}", "bash": "bash {file}", "r": "Rscript {file}", "go": "go run {file}",
           "dockerfile": "docker build -t app .", "terraform": "terraform plan", "hcl": "terraform plan",
           "kubectl": "kubectl apply -f {file}", "yaml": "kubectl apply -f {file}", "powershell": "./{file}",
           "githubactions": "git push", "ansible": "ansible-playbook {file}", "helm": "helm install app ./chart"}
EXT = {"python": "py", "javascript": "js", "java": "java", "c": "c", "cpp": "cpp", "csharp": "cs", "sql": "sql",
       "pyspark": "py", "bash": "sh", "r": "R", "go": "go", "vba": "bas", "excel": "xlsx", "typescript": "ts",
       "yaml": "yaml", "terraform": "tf", "hcl": "tf", "json": "json", "powershell": "ps1", "kql": "kql",
       "kubectl": "yaml", "githubactions": "yml", "ansible": "yml", "bicep": "bicep", "toml": "toml", "ini": "ini"}
LANG_ALIASES = {"py": "python", "python3": "python", "js": "javascript", "node": "javascript", "c++": "cpp",
                "c#": "csharp", "cs": "csharp", ".net": "csharp", "dotnet": "csharp", "spark": "pyspark",
                "databricks": "pyspark", "shell": "bash", "sh": "bash", "mysql": "sql", "postgresql": "sql",
                "postgres": "sql", "tsql": "sql", "t-sql": "sql", "sqlite": "sql", "vb": "vba", "ts": "typescript",
                "yml": "yaml", "docker": "dockerfile", "tf": "terraform", "ps1": "powershell", "pwsh": "powershell",
                "aws": "awscli", "az": "azcli", "azure-cli": "azcli", "k8s": "kubectl", "kubernetes": "kubectl",
                "github-actions": "githubactions", "zsh": "bash", "linux": "bash", "terminal": "bash"}


def norm_lang(lang: str) -> str:
    lang = (lang or "python").strip().lower()
    return LANG_ALIASES.get(lang, lang)


def default_ide(language: str) -> str:
    lang = norm_lang(language)
    return {"pyspark": "databricks", "excel": "excel", "vba": "vba", "bash": "terminal", "awscli": "terminal",
            "azcli": "terminal", "gcloud": "terminal", "kubectl": "terminal", "powershell": "terminal"}.get(lang, "vscode")


def code_of(live: dict) -> str:
    """The whole program: everything the steps type, in order."""
    return "".join(str(s.get("type") or "") for s in live.get("steps") or [])


def timeline(live: dict, duration: float) -> list[dict]:
    """Start and end time of each step, shared out by how much the teacher says in it (and how much it types)."""
    steps = live.get("steps") or []
    weights = []
    for s in steps:
        w = max(1.0, len(str(s.get("say") or "").split()) / 2.4)  # seconds of speech, roughly
        w = max(w, len(str(s.get("type") or "")) / 22)  # typing needs time too
        if s.get("run"):
            w = max(w, 3.0)
        weights.append(w)
    total = sum(weights) or 1
    start, out = 0.4, []
    usable = max(1.0, duration - 0.9)
    for s, w in zip(steps, weights):
        d = usable * w / total
        out.append({"t0": round(start, 3), "t1": round(start + d, 3)})
        start += d
    return out


def _esc(s: object) -> str:
    return _html.escape(str(s or ""))


def _excel_cells(code: str) -> list[tuple[str, str]]:
    out = []
    for line in code.splitlines():
        m = re.match(r"\s*([A-Z]{1,2}\d{1,3})\s*[:=]\s?(.*)$", line)
        if m:
            out.append((m.group(1), m.group(2).strip()))
    return out


def scene_html(live: dict, duration: float, *, width: int, height: int, heading: str = "", course: str = "",
               lang_ui: str = "en", primary: str = "#2563eb", captions: bool = True) -> str:
    language = norm_lang(live.get("language") or "python")
    ide = live.get("ide") if live.get("ide") in IDES else default_ide(language)
    file = str(live.get("file") or f"{'main' if language != 'java' else 'Main'}.{EXT.get(language, 'txt')}")[:40]
    steps = live.get("steps") or []
    times = timeline(live, duration)
    code = code_of(live)
    res = live.get("result") or {}
    hl_lang = {"vba": "vb.net", "pyspark": "python", "excel": "text", "dockerfile": "docker", "awscli": "bash",
               "azcli": "bash", "gcloud": "bash", "kubectl": "bash", "githubactions": "yaml", "ansible": "yaml",
               "helm": "bash", "jenkinsfile": "groovy", "bicep": "text"}.get(language, language)
    lines_html = highlight(code, hl_lang).split("\n") if code else [""]
    out_text = (str(res.get("stdout") or "") + (("\n" + str(res["stderr"])) if res.get("stderr") else "")).rstrip()
    out_lines = out_text.splitlines()[:40] or ([] if res.get("images") or res.get("grid") else ["(no output)"])
    data = {
        "steps": [{**t, "say": str(s.get("say") or ""), "type": len(str(s.get("type") or "")),
                   "hl": [int(x) for x in (s.get("highlight") or []) if str(x).isdigit()][:6],
                   "note": str(s.get("note") or "")[:140], "run": bool(s.get("run"))}
                  for s, t in zip(steps, times)],
        "ok": res.get("ok", True) is not False, "out": out_lines, "images": len(res.get("images") or []),
        "duration": duration, "ide": ide,
    }
    sim = ("<div class='simlbl'>" + ("उदाहरण output" if lang_ui == "hi" else "Example output") + "</div>"
           if res.get("simulated") and out_lines else "")
    cmd = str(live.get("command") or "").strip()[:160] or RUN_CMD.get(language, "run {file}").format(file=file)
    ok_word = "बढ़िया, चल गया!" if lang_ui == "hi" else "It works!"
    err_word = "Error: चलिए इसे समझते हैं" if lang_ui == "hi" else "An error: let's read it"
    imgs = "".join(f"<img class='plot' src='data:image/png;base64,{b}'>" for b in (res.get("images") or [])[:2])
    editor_lines = "".join(f"<div class='ln' data-i='{i + 1}'><span class='no'>{i + 1}</span><span class='src'>{l or ' '}</span></div>"
                           for i, l in enumerate(lines_html))
    grid_html = ""
    if ide == "excel" or res.get("grid"):
        grid_html = _grid(code if ide == "excel" else "", res.get("grid"))
    if ide in ("jupyter", "databricks"):
        body = f"""
<div class='nb {ide}'>
  <div class='nbbar'><span class='logo'>{'◆ Databricks' if ide == 'databricks' else '◎ Jupyter'}</span>
    <span class='nbname'>{_esc(file.rsplit('.', 1)[0])}.ipynb</span>
    <span class='cluster'>{'● Cluster: lesson-cluster' if ide == 'databricks' else 'Python 3 (ipykernel) ●'}</span></div>
  <div class='cell'><div class='prompt' id='prompt'>[ ]:</div>
    <div class='cellbody'><div class='runbtn' id='runbtn'>▶</div><div class='editor' id='editor'>{editor_lines}</div></div></div>
  <div class='nbout' id='term'><div class='spin' id='spin'>Running…</div>{sim}<pre id='out'></pre>{imgs}{grid_html}</div>
</div>"""
    elif ide == "excel":
        body = f"""
<div class='xl'>
  <div class='xlbar'><span class='xlogo'>X</span> Book1.xlsx – Excel</div>
  <div class='fbar'><span class='namebox' id='namebox'>A1</span><span class='fx'>fx</span><span class='formula' id='formula'></span></div>
  <div id='gridwrap'>{grid_html}</div>
  <div class='hidden'><div class='editor' id='editor'>{editor_lines}</div></div>
  <div class='nbout' id='term' style='display:none'><div class='spin' id='spin'></div>{sim}<pre id='out'></pre></div>
</div>"""
    else:
        vba = ide == "vba"
        body = f"""
<div class='win {"vbe" if vba else "tty" if ide == "terminal" else "vsc"}'>
  <div class='titlebar'><span class='dots'><i></i><i></i><i></i></span>
    <span class='ttl'>{'Microsoft Visual Basic for Applications – Book1.xlsm' if vba else ('Terminal — ' + _esc(course or 'lesson')) if ide == 'terminal' else _esc(file) + ' — ' + _esc(course or 'lesson')}</span></div>
  <div class='main'>
    <div class='side'>{'<div class="vbtree"><b>VBAProject (Book1)</b><div>📁 Microsoft Excel Objects</div><div>&nbsp;&nbsp;Sheet1</div><div>📁 Modules</div><div class="on">&nbsp;&nbsp;Module1</div></div>' if vba else '<div class="explorer"><div class="ex">EXPLORER</div><div class="on">📄 ' + _esc(file) + '</div></div>'}</div>
    <div class='edcol'>
      <div class='tabs'><span class='tab on'>{'Module1 (Code)' if vba else _esc(file)}</span></div>
      <div class='editor' id='editor'>{editor_lines}</div>
      <div class='term' id='term'><div class='thead'>{'IMMEDIATE / SHEET1' if vba else 'TERMINAL'}</div>
        <div class='tbody'><div class='cmd'>{'' if vba or ide == 'terminal' else '<span class="ps">PS C:\\lesson&gt;</span> ' + _esc(cmd)}</div>
        <div class='spin' id='spin'>{'Running macro…' if vba else 'Running…'}</div>{sim}<pre id='out'></pre>{imgs}{grid_html}</div></div>
    </div>
  </div>
</div>"""
    css = _CSS.replace("__PRIMARY__", primary).replace("__FONT__", FONT).replace("__MONO__", MONO)
    return f"""<!doctype html><html><head><meta charset='utf-8'><style>
:root{{--w:{width}px;--h:{height}px}}{css}</style></head><body>
<div class='stage'>
  <div class='head'><span class='chip'>{'Live coding' if lang_ui != 'hi' else 'Live coding'}</span><span class='h'>{_esc(heading)}</span></div>
  {body}
  <div class='callout' id='callout'><b>💡</b><span id='note'></span></div>
  <div class='badge ok' id='okb'>✅ {_esc(ok_word)}</div><div class='badge err' id='errb'>⚠️ {_esc(err_word)}</div>
  <div class='confetti' id='conf'>{''.join(f'<i style="left:{(i * 37) % 100}%;background:hsl({(i * 47) % 360},90%,60%);animation-delay:0s"></i>' for i in range(26))}</div>
  <div class='cap' id='cap' style='{"" if captions else "visibility:hidden"}'></div>
</div>
<script>
const D = {json.dumps(data)};
const XL = {json.dumps(_excel_cells(code) if ide == "excel" else [])};
{_JS}
</script></body></html>"""


def _grid(code: str, grid: list | None) -> str:
    """A small spreadsheet: the values from the run (grid), or the cells the code fills (formulas shown until run)."""
    cells = dict(_excel_cells(code))
    rows = max([len(grid or [])] + [int(re.sub(r"[A-Z]", "", k)) for k in cells] + [6])
    cols = max([max((len(r) for r in grid or [[]]), default=0)] + [ord(re.sub(r"\d", "", k)[-1]) - 64 for k in cells] + [5])
    rows, cols = min(rows + 1, 14), min(cols + 1, 8)
    head = "<tr><th></th>" + "".join(f"<th>{chr(65 + c)}</th>" for c in range(cols)) + "</tr>"
    body = ""
    for r in range(rows):
        tds = ""
        for c in range(cols):
            ref = f"{chr(65 + c)}{r + 1}"
            after = ""
            if grid and r < len(grid) and c < len(grid[r]) and grid[r][c] not in (None, ""):
                after = grid[r][c]
            src = cells.get(ref, "")
            if not after and src and not src.startswith("="):
                after = src
            tds += f"<td data-ref='{ref}' data-after='{_esc(after)}' data-src='{_esc(src)}'></td>"
        body += f"<tr><th>{r + 1}</th>{tds}</tr>"
    return f"<table class='grid' id='grid'>{head}{body}</table>"


_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{width:var(--w);height:var(--h);overflow:hidden;background:#0b1020;font-family:__FONT__;color:#e6edf3}
.stage{position:absolute;inset:0;padding:2.2% 3% 11% 3%;background:radial-gradient(1200px 700px at 90% -20%,__PRIMARY__55,transparent 60%),radial-gradient(900px 600px at -10% 120%,#7c3aed40,transparent 60%),#0b1020;display:flex;flex-direction:column;gap:1.4vh}
.head{display:flex;align-items:center;gap:14px}
.chip{background:#ef4444;color:#fff;font-weight:800;font-size:2.1vh;padding:.5vh 1.1vh;border-radius:8px;letter-spacing:.04em;text-transform:uppercase}
.chip:before{content:'● ';animation:blink 1s steps(2) infinite}
.h{font-size:3.6vh;font-weight:800;color:#fff}
.win{flex:1;border-radius:14px;overflow:hidden;box-shadow:0 30px 80px #0009,0 0 0 1px #ffffff14;display:flex;flex-direction:column;background:#1e1e1e;min-height:0}
.titlebar{height:4.2vh;background:#323233;display:flex;align-items:center;gap:14px;padding:0 14px;font-size:1.9vh;color:#ccc}
.dots i{display:inline-block;width:1.3vh;height:1.3vh;border-radius:50%;margin-right:6px;background:#ff5f57}.dots i:nth-child(2){background:#febc2e}.dots i:nth-child(3){background:#28c840}
.ttl{flex:1;text-align:center;margin-right:80px}
.main{flex:1;display:flex;min-height:0}
.side{width:17%;background:#252526;font-size:1.8vh;color:#bbb;padding:1.2vh 1vh}
.ex{font-size:1.5vh;letter-spacing:.1em;color:#888;margin-bottom:1vh}
.side .on{background:#37373d;color:#fff;padding:.4vh .6vh;border-radius:4px}
.edcol{flex:1;display:flex;flex-direction:column;min-width:0}
.tabs{height:4vh;background:#2d2d2d;display:flex}
.tab{padding:0 2vh;display:flex;align-items:center;font-size:1.9vh;color:#999}.tab.on{background:#1e1e1e;color:#fff;border-top:2px solid __PRIMARY__}
.editor{flex:1;overflow:hidden;position:relative;padding:1vh 0;font-family:__MONO__;font-size:2.55vh;line-height:1.5;white-space:pre}
.inner{position:relative;transition:none}
.ln{display:flex;position:relative;padding-right:2vh}
.ln .no{width:6vh;text-align:right;padding-right:2vh;color:#6e7681;flex:none}
.ln.hl{background:linear-gradient(90deg,#facc1533,#facc1511)}.ln.hl .no{color:#facc15}
.ln.cur .no{color:#c6c6c6}
.c{visibility:hidden}.c.v{visibility:visible}
.caret{display:inline-block;width:.12em;height:1.15em;background:#aeafad;vertical-align:text-bottom;margin-left:-1px}
.term{height:0;background:#181818;border-top:1px solid #333;overflow:hidden;transition:none;font-family:__MONO__}
.thead{font-size:1.5vh;letter-spacing:.1em;color:#888;padding:.8vh 2vh;border-bottom:1px solid #2a2a2a}
.tbody{padding:1vh 2vh;font-size:2.3vh;line-height:1.45}
.cmd{color:#ccc}.ps{color:#4ec9b0}
#out{white-space:pre-wrap;font-family:__MONO__;color:#e6edf3}
#out .e{color:#f87171}
.simlbl{display:none;font-size:1.5vh;letter-spacing:.08em;text-transform:uppercase;color:#9ca3af;margin:.4vh 0}
.spin{color:#facc15;display:none}.spin:before{content:'⟳ ';display:inline-block}
.plot{max-height:22vh;margin-top:1vh;border-radius:8px;background:#fff;display:none}
.vbe{background:#fff;color:#000}.vbe .titlebar{background:#dbe5f1;color:#1f3864}.vbe .side{background:#f3f3f3;color:#222}.vbe .tabs{background:#e9e9e9}.vbe .tab.on{background:#fff;color:#000}
.vbe .editor{background:#fff}.vbe .ln .no{color:#999}.vbe .src{filter:none}.vbe .term{background:#fafafa;border-top:1px solid #ccc}.vbe #out{color:#111}.vbe .caret{background:#000}
.tty .side,.tty .tabs,.tty .thead,.tty .cmd{display:none}.tty .editor{background:#0c0c0c;flex:none;max-height:40%;padding-top:2vh}
.tty .ln .no{display:none}.tty .ln .src:before{content:'$ ';color:#4ec9b0}.tty .ln.hl{background:#facc1522}
.tty .term{background:#0c0c0c;border-top:none;flex:1}.tty .tbody{padding-left:3vh}.tty .edcol{background:#0c0c0c}
.vbtree div{padding:.25vh 0}.vbtree b{display:block;margin-bottom:.6vh}
.nb{flex:1;border-radius:14px;overflow:hidden;background:#fff;color:#111;box-shadow:0 30px 80px #0009;display:flex;flex-direction:column;min-height:0}
.nbbar{height:5vh;display:flex;align-items:center;gap:2vh;padding:0 2vh;border-bottom:1px solid #e5e7eb;font-size:2vh}
.nb.databricks .nbbar{background:#1b3139;color:#fff}.nb.databricks .logo{color:#ff3621;font-weight:800}.nb.jupyter .logo{color:#f37726;font-weight:800}
.nbname{flex:1}.cluster{font-size:1.7vh;color:#16a34a}.nb.databricks .cluster{color:#4ade80}
.cell{display:flex;gap:1vh;padding:2vh 2vh 0 1vh}
.prompt{width:8vh;text-align:right;font-family:__MONO__;font-size:2vh;color:#1d4ed8;padding-top:1.2vh}
.cellbody{flex:1;display:flex;border:1px solid #d1d5db;border-left:4px solid __PRIMARY__;border-radius:6px;background:#f7f7f7;min-height:10vh;position:relative}
.runbtn{width:4.5vh;display:flex;align-items:flex-start;justify-content:center;padding-top:1vh;color:#16a34a;font-size:2.4vh}
.runbtn.press{transform:scale(1.35);color:#22c55e}
.nb .editor{background:transparent;color:#111;max-height:44vh;flex:1;padding:1.2vh 0}.nb .ln .no{display:none}.nb .caret{background:#111}
.nb .src span{filter:saturate(1.2) brightness(.75)}
.nbout{padding:1.5vh 2vh 1vh 11vh;display:none}.nbout #out{color:#111}
.xl{flex:1;background:#fff;border-radius:14px;overflow:hidden;color:#111;display:flex;flex-direction:column;box-shadow:0 30px 80px #0009}
.xlbar{height:4.6vh;background:#107c41;color:#fff;display:flex;align-items:center;gap:1.4vh;padding:0 2vh;font-size:2vh}
.xlogo{background:#fff;color:#107c41;font-weight:900;padding:0 .8vh;border-radius:4px}
.fbar{display:flex;align-items:center;border-bottom:1px solid #d4d4d4;height:5vh;font-size:2.3vh}
.namebox{width:12vh;border-right:1px solid #d4d4d4;text-align:center}.fx{padding:0 1.5vh;color:#666;font-style:italic}
.formula{font-family:__MONO__}
.grid{border-collapse:collapse;font-size:2.2vh;margin:1vh;background:#fff;color:#111}
.grid th{background:#f3f3f3;color:#555;font-weight:500;border:1px solid #d4d4d4;padding:.4vh 1.2vh;min-width:4vh}
.grid td{border:1px solid #e1e1e1;padding:.5vh 1.2vh;min-width:13vh;height:4vh;font-family:__MONO__}
.grid td.sel{outline:3px solid #107c41;outline-offset:-2px;background:#e8f5ee}
.grid td.flash{background:#fef9c3}
.hidden{display:none}
.callout{position:absolute;right:4%;max-width:38%;background:#fffbe6;color:#1f2937;border-radius:14px;padding:1.4vh 1.8vh;font-size:2.4vh;line-height:1.35;box-shadow:0 18px 40px #0007;display:none;gap:1vh;border-left:6px solid #facc15}
.callout b{margin-right:.6vh}
.badge{position:absolute;top:12%;right:5%;font-size:3.2vh;font-weight:800;padding:1vh 2vh;border-radius:999px;display:none}
.badge.ok{background:#16a34a;color:#fff;box-shadow:0 10px 30px #16a34a88}.badge.err{background:#dc2626;color:#fff}
.confetti{position:absolute;inset:0;pointer-events:none;display:none;overflow:hidden}
.confetti i{position:absolute;top:-4%;width:1.1vh;height:2vh;border-radius:2px}
.cap{position:absolute;left:6%;right:6%;bottom:2.4%;min-height:6vh;display:flex;align-items:center;justify-content:center;text-align:center;font-size:3vh;font-weight:600;color:#fff;background:#000a;border-radius:14px;padding:1vh 2vh;line-height:1.3}
.cap:empty{display:none}
@keyframes blink{50%{opacity:0}}
@media (max-aspect-ratio:1/1){
  .stage{padding:16% 3.5% 30% 3.5%}.side{display:none}.h{font-size:2.4vh}.chip{font-size:1.5vh}
  .editor{font-size:1.85vh}.tbody{font-size:1.7vh}.titlebar,.tabs{height:3vh;font-size:1.4vh}.ttl{margin-right:0}
  .term{max-height:42%}.callout{left:5%;right:5%;max-width:none;font-size:1.9vh}.badge{font-size:2.4vh;top:9%}
  .nbout{padding-left:3vh}.prompt{width:5vh;font-size:1.5vh}.grid{font-size:1.6vh}.grid td{min-width:9vh}
}
"""

_JS = r"""
const ed = document.getElementById('editor');
const lines = [...ed.querySelectorAll('.ln')];
const chars = [];
// split highlighted code into one span per character (colours kept), so typing can reveal them one by one
lines.forEach((ln, li) => {
  const src = ln.querySelector('.src');
  const walk = (node) => {
    [...node.childNodes].forEach(n => {
      if (n.nodeType === 3) {
        const frag = document.createDocumentFragment();
        for (const ch of n.textContent) { const s = document.createElement('span'); s.className = 'c'; s.textContent = ch; s.dataset.l = li; frag.appendChild(s); chars.push(s); }
        n.replaceWith(frag);
      } else walk(n);
    });
  };
  walk(src);
  chars.push({nl: true, l: li});  // the newline at the end of the line
});
const inner = document.createElement('div'); inner.className = 'inner';
while (ed.firstChild) inner.appendChild(ed.firstChild); ed.appendChild(inner);
const caret = document.createElement('span'); caret.className = 'caret';
const term = document.getElementById('term'), out = document.getElementById('out'), spin = document.getElementById('spin');
const cap = document.getElementById('cap'), callout = document.getElementById('callout'), note = document.getElementById('note');
const okb = document.getElementById('okb'), errb = document.getElementById('errb'), conf = document.getElementById('conf');
const plots = [...document.querySelectorAll('.plot')], cells = [...document.querySelectorAll('.grid td')];
const prompt = document.getElementById('prompt'), runbtn = document.getElementById('runbtn');
const formula = document.getElementById('formula'), namebox = document.getElementById('namebox');
const isNb = D.ide === 'jupyter' || D.ide === 'databricks', isXl = D.ide === 'excel';
// where each step's typing starts and ends (in characters, newlines included)
let pos = 0;
D.steps.forEach(s => { s.c0 = pos; pos += s.type; s.c1 = pos; });
const TOTAL = pos;
const ease = x => x < 0 ? 0 : x > 1 ? 1 : x;
let last = null;
function state(t) {
  let typed = 0, step = null, run = null, hl = null;
  for (const s of D.steps) {
    if (t >= s.t0) step = s;
    if (s.type) {
      const dur = Math.min(s.t1 - s.t0, Math.max(.6, s.type / 24)) * .92;
      typed = t >= s.t0 ? Math.max(typed, s.c0 + Math.round(s.type * ease((t - s.t0) / dur))) : typed;
    }
    if (s.run && t >= s.t0) run = s;
    if (s.hl.length && t >= s.t0 && t < s.t1) hl = s;
  }
  return {typed: Math.min(typed, TOTAL), step, run, hl};
}
window.__activeAt = (t) => true;
window.__seek = (t) => {
  const st = state(t);
  // typing: reveal characters, caret after the last one, scroll to keep it in view
  let n = 0, curLine = 0;
  for (const c of chars) {
    const on = n < st.typed;
    if (c.nl) { if (on) curLine = c.l + 1; } else { c.classList.toggle('v', on); if (on) curLine = +c.dataset.l; }
    n++;
  }
  const lastChar = [...chars].slice(0, st.typed).reverse().find(c => !c.nl);
  if (lastChar && chars[st.typed - 1] && !chars[st.typed - 1].nl) lastChar.after(caret);
  else { const ln = lines[Math.min(curLine, lines.length - 1)]; ln && ln.querySelector('.src').prepend(caret); }
  caret.style.visibility = (!st.run && Math.floor(t * 2.2) % 2 === 0) || (st.step && st.typed < (st.step.c1 || 0)) ? 'visible' : 'hidden';
  lines.forEach((ln, i) => { ln.classList.toggle('cur', i === curLine); ln.classList.toggle('hl', !!st.hl && st.hl.hl.includes(i + 1)); });
  const lh = lines[0] ? lines[0].offsetHeight : 30;
  const focus = st.hl ? Math.max(...st.hl.hl) - 1 : curLine;
  const maxScroll = Math.max(0, inner.scrollHeight - ed.clientHeight + lh * .5);
  inner.style.transform = `translateY(${-Math.min(maxScroll, Math.max(0, (focus + 2.5) * lh - ed.clientHeight))}px)`;
  // the line being explained gets a callout next to it
  if (st.hl && st.hl.note) {
    const ln = lines[Math.min(st.hl.hl[0] - 1, lines.length - 1)];
    const r = ln.getBoundingClientRect();
    callout.style.display = 'flex'; note.textContent = st.hl.note;
    callout.style.top = Math.min(innerHeight * .7, Math.max(innerHeight * .12, r.top - 6)) + 'px';
    callout.style.opacity = ease((t - st.hl.t0) / .35);
  } else callout.style.display = 'none';
  // excel: the cell being typed shows in the formula bar
  if (isXl) {
    let shownTo = 0; const done = st.typed;
    let acc = 0, curRef = 'A1', curSrc = '';
    for (const [ref, src] of XL) { acc += src.length + ref.length + 3; if (acc <= done + ref.length + 3) { curRef = ref; curSrc = src; } }
    namebox.textContent = curRef; formula.textContent = curSrc;
    cells.forEach(td => {
      const ref = td.dataset.ref, src = td.dataset.src, after = td.dataset.after;
      const idx = XL.findIndex(x => x[0] === ref);
      const typedIt = idx >= 0 && XL.slice(0, idx + 1).reduce((a, x) => a + x[1].length + x[0].length + 3, 0) <= done + ref.length + 3;
      td.classList.toggle('sel', ref === curRef && !st.run);
      td.textContent = st.run && t >= st.run.t0 + .9 ? after : typedIt ? (src.startsWith('=') ? src : after) : (src ? '' : after);
      td.classList.toggle('flash', !!(st.run && src.startsWith('=') && t >= st.run.t0 + .9 && t < st.run.t0 + 2.2));
    });
  }
  // running: terminal or output appears, a spinner, then the output line by line
  if (st.run) {
    const k = t - st.run.t0;
    if (!isXl) {
      term.style.display = isNb ? 'block' : '';
      if (!isNb) term.style.height = D.ide === 'terminal' ? 'auto' : (Math.min(1, k / .35) * 38) + '%';
    }
    if (runbtn) runbtn.classList.toggle('press', k < .3);
    if (prompt) prompt.textContent = k < .9 ? '[*]:' : '[1]:';
    spin.style.display = k < .9 ? 'block' : 'none';
    const shown = k < .9 ? 0 : Math.ceil(ease((k - .9) / Math.max(.6, Math.min(2.2, D.out.length * .18))) * D.out.length);
    document.querySelectorAll('.simlbl').forEach(e => e.style.display = shown ? 'block' : 'none');
    out.innerHTML = D.out.slice(0, shown).map(l => /error|exception|traceback/i.test(l) ? `<span class="e">${esc(l)}</span>` : esc(l)).join('\n');
    plots.forEach(p => p.style.display = k > 1.6 ? 'block' : 'none');
    const fin = k > .9 + Math.min(2.2, D.out.length * .18);
    okb.style.display = fin && D.ok && k < 4.5 ? 'block' : 'none';
    errb.style.display = fin && !D.ok && k < 5 ? 'block' : 'none';
    conf.style.display = fin && D.ok && k < 3.6 ? 'block' : 'none';
    if (conf.style.display === 'block') [...conf.children].forEach((c, i) => { const p = (k - .9 - Math.min(2.2, D.out.length * .18)); c.style.transform = `translateY(${p * (55 + i % 5 * 12)}vh) rotate(${p * 360 * (i % 2 ? 1 : -1)}deg)`; });
  } else {
    if (!isNb && !isXl) term.style.height = '0';
    if (isNb) term.style.display = 'none';
    spin.style.display = 'none'; okb.style.display = errb.style.display = conf.style.display = 'none';
  }
  cap.textContent = st.step ? st.step.say : '';
};
function esc(s) { return s.replace(/[&<>]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;'}[c])); }
window.__seek(0);
"""
