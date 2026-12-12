#!/usr/bin/env python3
"""Generate docs/architecture.drawio from the source tree.

Stdlib only. Re-run after changing modules, classes or imports:

    python3 tools/gen_drawio.py

Pages 2, 3 and 6 are derived from the AST, so they track the code. Pages 1, 4
and 5 are hand-laid flows written below; if you change the CLI dispatch in
cli/runner.py or JobFeedScraper.collect in scrapers/job_feed.py, update them
here too. The verify() step at the end fails loudly if a function or class
named in a hand-laid page no longer exists.
"""

from __future__ import annotations

import ast
import html
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
PKG = "linkedin_scraper"
OUT = ROOT / "docs" / "architecture.drawio"

# --------------------------------------------------------------------------
# Palette (one colour per layer, reused on every page)
# --------------------------------------------------------------------------
LAYER_COLORS = {
    "entry": ("#f5f5f5", "#666666"),
    "cli": ("#dae8fc", "#6c8ebf"),
    "scrapers": ("#d5e8d4", "#82b366"),
    "core": ("#fff2cc", "#d6b656"),
    "models": ("#e1d5e7", "#9673a6"),
    "callbacks": ("#ffe6cc", "#d79b00"),
    "external": ("#f8cecc", "#b85450"),
    "tests": ("#eeeeee", "#999999"),
}


def layer_of(mod: str) -> str:
    parts = mod.split(".")
    if len(parts) == 1 or parts[1] == "__main__":
        return "entry"
    if parts[1] == "callbacks":
        return "callbacks"
    return parts[1]


# --------------------------------------------------------------------------
# AST scan
# --------------------------------------------------------------------------
@dataclass
class ClassInfo:
    name: str
    module: str
    bases: List[str]
    public: List[str]
    private: List[str]
    fields: List[Tuple[str, str]]  # (name, annotation source)
    returns: Dict[str, str]  # method -> return annotation source
    is_dataclass: bool = False


@dataclass
class ModuleInfo:
    name: str
    path: Path
    loc: int
    tree: ast.Module
    imports: Set[str] = field(default_factory=set)  # resolved intra-package modules
    third_party: Set[str] = field(default_factory=set)
    classes: List[ClassInfo] = field(default_factory=list)
    functions: List[str] = field(default_factory=list)


def module_name(path: Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def is_package(mod: str, modules: Dict[str, ModuleInfo]) -> bool:
    return modules[mod].path.name == "__init__.py"


def resolve_relative(current: str, is_pkg: bool, level: int, target: Optional[str]) -> str:
    base = current.split(".")
    if not is_pkg:
        base = base[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    if target:
        base = base + target.split(".")
    return ".".join(base)


STDLIB_HINT = set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}


def scan(paths: List[Path]) -> Dict[str, ModuleInfo]:
    modules: Dict[str, ModuleInfo] = {}
    for p in paths:
        text = p.read_text(encoding="utf-8")
        modules[module_name(p)] = ModuleInfo(
            name=module_name(p), path=p, loc=len(text.splitlines()), tree=ast.parse(text)
        )

    # Map package-level names to the submodule that actually defines them, so
    # `from ..core import is_logged_in` becomes an edge to core.auth, not core.
    reexports: Dict[str, Dict[str, str]] = defaultdict(dict)
    for mod in modules.values():
        if mod.path.name != "__init__.py":
            continue
        for node in mod.tree.body:
            if isinstance(node, ast.ImportFrom) and node.level:
                src = resolve_relative(mod.name, True, node.level, node.module)
                for alias in node.names:
                    reexports[mod.name][alias.asname or alias.name] = src

    def deep_resolve(pkg: str, name: str) -> str:
        seen = set()
        while pkg in reexports and name in reexports[pkg] and pkg not in seen:
            seen.add(pkg)
            pkg = reexports[pkg][name]
        return pkg

    for mod in modules.values():
        pkg_flag = mod.path.name == "__init__.py"
        for node in ast.walk(mod.tree):
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    target = resolve_relative(mod.name, pkg_flag, node.level, node.module)
                elif node.module and node.module.startswith(PKG):
                    target = node.module
                else:
                    top = (node.module or "").split(".")[0]
                    if top and top not in STDLIB_HINT:
                        mod.third_party.add(top)
                    continue
                for alias in node.names:
                    sub = f"{target}.{alias.name}"
                    if sub in modules:
                        dest = sub
                    elif target in modules and is_package(target, modules) and target != mod.name:
                        dest = deep_resolve(target, alias.name)
                    else:
                        dest = target
                    if dest in modules and dest != mod.name:
                        mod.imports.add(dest)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if alias.name.startswith(PKG):
                        if alias.name in modules:
                            mod.imports.add(alias.name)
                    elif top not in STDLIB_HINT:
                        mod.third_party.add(top)

        for node in mod.tree.body:
            if isinstance(node, ast.ClassDef):
                methods = [
                    f for f in node.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
                fields = [
                    (f.target.id, ast.unparse(f.annotation))
                    for f in node.body
                    if isinstance(f, ast.AnnAssign) and isinstance(f.target, ast.Name)
                ]
                mod.classes.append(
                    ClassInfo(
                        name=node.name,
                        module=mod.name,
                        bases=[ast.unparse(b) for b in node.bases],
                        public=[m.name for m in methods if not m.name.startswith("_") or m.name == "__init__"],
                        private=[m.name for m in methods if m.name.startswith("_") and m.name != "__init__"],
                        fields=fields,
                        returns={m.name: ast.unparse(m.returns) for m in methods if m.returns is not None},
                        is_dataclass=any("dataclass" in ast.unparse(d) for d in node.decorator_list),
                    )
                )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                mod.functions.append(node.name)
    return modules


# --------------------------------------------------------------------------
# draw.io writer
# --------------------------------------------------------------------------
class Page:
    def __init__(self, name: str, width: int = 1600, height: int = 1200):
        self.name = name
        self.diagram = ET.Element("diagram", id=re.sub(r"\W+", "-", name.lower()), name=name)
        self.model = ET.SubElement(
            self.diagram,
            "mxGraphModel",
            dx="1400", dy="900", grid="1", gridSize="10", guides="1", tooltips="1",
            connect="1", arrows="1", fold="1", page="1", pageScale="1",
            pageWidth=str(width), pageHeight=str(height), math="0", shadow="0",
        )
        self.root = ET.SubElement(self.model, "root")
        ET.SubElement(self.root, "mxCell", id="0")
        ET.SubElement(self.root, "mxCell", id="1", parent="0")
        self.ids: Set[str] = {"0", "1"}
        self.edges: List[Tuple[str, str, str]] = []
        self._n = 0

    def _id(self, hint: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_]+", "_", hint).strip("_") or "c"
        cid = base
        while cid in self.ids:
            self._n += 1
            cid = f"{base}_{self._n}"
        self.ids.add(cid)
        return cid

    def box(self, hint, label, x, y, w, h, style, parent="1") -> str:
        cid = self._id(hint)
        cell = ET.SubElement(
            self.root, "mxCell", id=cid, value=label, style=style, vertex="1", parent=parent
        )
        ET.SubElement(
            cell, "mxGeometry", x=str(int(x)), y=str(int(y)), width=str(int(w)),
            height=str(int(h)), **{"as": "geometry"},
        )
        return cid

    def edge(self, src, tgt, label="", style="", hint=None, points=None) -> str:
        cid = self._id(hint or f"e_{src}_{tgt}")
        base = ("edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;endFill=1;"
                "labelBackgroundColor=#ffffff;fontColor=#333333;fontSize=10;")
        cell = ET.SubElement(
            self.root, "mxCell", id=cid, value=label, style=base + style,
            edge="1", parent="1", source=src, target=tgt,
        )
        geo = ET.SubElement(cell, "mxGeometry", relative="1", **{"as": "geometry"})
        if points:
            arr = ET.SubElement(geo, "Array", **{"as": "points"})
            for x, y in points:
                ET.SubElement(arr, "mxPoint", x=str(int(x)), y=str(int(y)))
        self.edges.append((cid, src, tgt))
        return cid


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def node_style(layer: str, extra: str = "") -> str:
    fill, stroke = LAYER_COLORS[layer]
    return f"rounded=1;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};fontColor=#222222;{extra}"


def lane_style(layer: str) -> str:
    fill, stroke = LAYER_COLORS[layer]
    return (
        f"shape=swimlane;html=1;startSize=26;horizontal=1;verticalAlign=top;fillColor={fill};"
        f"strokeColor={stroke};swimlaneFillColor=#ffffff;fontStyle=1;fontColor=#222222;rounded=1;arcSize=4;"
    )


NOTE = "shape=note;fontColor=#222222;whiteSpace=wrap;html=1;size=14;fillColor=#fffde7;strokeColor=#b0a060;align=left;verticalAlign=top;spacingLeft=8;spacingTop=4;"
DECISION = "shape=rhombus;perimeter=rhombusPerimeter;fontColor=#222222;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#333333;"
TERMINAL = "rounded=1;arcSize=50;whiteSpace=wrap;html=1;fillColor=#333333;fontColor=#ffffff;strokeColor=#333333;"
ERROR = node_style("external", "dashed=1;")
TEXT = "text;html=1;fillColor=none;strokeColor=none;fontColor=#222222;"
HEX = "rounded=1;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#333333;strokeWidth=2;dashed=0;fontColor=#222222;"
TITLE = "text;html=1;fillColor=none;strokeColor=none;fontColor=#222222;fontSize=20;fontStyle=1;align=left;verticalAlign=top;"


def title(page: Page, text: str, sub: str = "") -> None:
    label = f"{esc(text)}" + (f"<br><font style='font-size:12px;font-weight:normal'>{esc(sub)}</font>" if sub else "")
    page.box("title", label, 20, 10, 1400, 50, TITLE)


# --------------------------------------------------------------------------
# Page 1: architecture overview (hand-laid)
# --------------------------------------------------------------------------
def page_overview(mods: Dict[str, ModuleInfo]) -> Page:
    p = Page("1 Architecture overview", 1700, 1100)
    title(p, "linkedin_scraper: architecture overview",
          "Layers top to bottom; arrows point from caller to callee. Python callers enter at the Scrapers layer, shell/agent callers enter through the CLI.")

    def m(name):
        return mods[f"linkedin_scraper.{name}"].loc

    cli_loc = sum(v.loc for k, v in mods.items() if k.startswith("linkedin_scraper.cli"))
    small = "<font style='font-size:10px'>"

    user = p.box("user", "<b>Caller</b><br>shell · agent · Python script", 560, 70, 260, 50, node_style("entry"))
    pyapi = p.box("pyapi", f"<b>Python API</b><br>{small}linkedin_scraper/__init__.py re-exports<br>scrapers, models, core, callbacks</font>",
                  100, 150, 300, 70, node_style("entry"))
    cli = p.box("cli", f"<b>CLI layer</b> (cli/, {cli_loc} LOC)<br>{small}"
                "parser.py: argparse subcommands<br>runner.py: run_command dispatch, auth, JSON out<br>"
                "session.py: auth-source precedence, URL validation<br>errors.py: exception → exit code + hint<br>"
                "callbacks.py: progress to stderr</font>",
                860, 130, 400, 120, node_style("cli", "align=left;spacingLeft=8;"))
    out = p.box("stdout", f"<b>Output contract</b><br>{small}stdout: JSON only<br>stderr: progress · errors · warnings<br>exit code 0–8, 130</font>",
                1320, 150, 240, 80, node_style("external"))
    p.edge(user, pyapi, "import", "exitX=0;exitY=0.5;entryX=0.5;entryY=0;")
    p.edge(user, cli, "linkedin-scraper …", "exitX=1;exitY=0.5;entryX=0.5;entryY=0;")
    p.edge(cli, out, "write_json_output")

    lane = p.box("scrapers_lane", "Scrapers layer (scrapers/): one class per LinkedIn page type",
                 40, 300, 1360, 250, lane_style("scrapers"))
    base = p.box("base", f"<b>BaseScraper</b> · base.py · {m('scrapers.base')} LOC<br>{small}navigate_and_wait, scroll, safe_extract_text / safe_click,<br>ensure_logged_in, check_rate_limit</font>",
                 480, 36, 400, 60, node_style("scrapers"), parent=lane)
    scr_rows = [("PersonScraper", "person"), ("CompanyScraper", "company"), ("CompanyPostsScraper", "company_posts"),
                ("JobScraper", "job"), ("JobSearchScraper", "job_search"), ("JobFeedScraper", "job_feed")]
    for i, (cls, f) in enumerate(scr_rows):
        cid = p.box(cls, f"<b>{cls}</b><br>{small}{f}.py · {m('scrapers.' + f)} LOC</font>",
                    20 + i * 222, 130, 205, 50, node_style("scrapers"), parent=lane)
        p.edge(cid, base, "", "endArrow=block;endFill=0;endSize=10;exitX=0.5;exitY=0;entryX=0.5;entryY=1;", hint=f"inh_{cls}")
    p.box("scr_note", f"{small}Contract: <b>Scraper(page, callback)</b> → <b>await .scrape(url)</b> returns a pydantic model. "
          "Two differ: JobSearchScraper.search → list[str] URLs; JobFeedScraper.collect → FeedResult.</font>",
          20, 195, 1320, 36, TEXT + "whiteSpace=wrap;align=left;", parent=lane)
    p.edge(pyapi, lane, "", "exitX=0.5;exitY=1;entryX=0.1;entryY=0;")
    p.edge(cli, lane, "scraper_factories", "exitX=0.3;exitY=1;entryX=0.7;entryY=0;")

    Y = 640
    core = p.box("core_lane", "Core layer (core/)", 40, Y, 760, 230, lane_style("core"))
    p.box("browser", f"<b>BrowserManager</b><br>{small}browser.py · {m('core.browser')} LOC<br>Playwright lifecycle, stealth args,<br>save/load session JSON</font>", 20, 40, 220, 80, node_style("core"), parent=core)
    p.box("auth", f"<b>auth</b><br>{small}auth.py · {m('core.auth')} LOC<br>login_with_cookie / credentials,<br>wait_for_manual_login, is_logged_in</font>", 260, 40, 230, 80, node_style("core"), parent=core)
    p.box("utils", f"<b>utils</b><br>{small}utils.py · {m('core.utils')} LOC<br>retry_async, detect_rate_limit,<br>scroll, see-more, modal close</font>", 510, 40, 230, 80, node_style("core"), parent=core)
    p.box("exc", f"<b>exceptions</b><br>{small}LinkedInScraperException + 6 subclasses (the CLI maps each to an exit code)</font>", 20, 140, 720, 60, node_style("core"), parent=core)

    models = p.box("models_lane", "Models layer (models/): pydantic v2", 830, Y, 330, 230, lane_style("models"))
    p.box("models_list", "<font style='font-size:11px'><b>Person</b> (+ Experience, Education,<br>Contact, Accomplishment, Interest)<br><b>Company</b> (+ CompanySummary, Employee)<br><b>Job</b>, <b>JobFeedItem</b>, <b>Post</b><br><i>.to_dict() / .to_json() on top-level models</i></font>",
          20, 40, 290, 160, node_style("models", "align=left;spacingLeft=8;"), parent=models)
    cbl = p.box("cb_lane", "callbacks.py", 1190, Y, 210, 230, lane_style("callbacks"))
    p.box("cb_list", "<font style='font-size:11px'><b>ProgressCallback</b> (ABC)<br>Console · Silent ·<br>JSONLog · Multi<br>+ cli StderrProgressCallback<br><br><i>on_start · on_progress ·<br>on_complete · on_error</i></font>",
          15, 40, 180, 160, node_style("callbacks", "align=left;spacingLeft=6;"), parent=cbl)

    # scrapers -> lower layers (straight down)
    p.edge(lane, core, "uses", "exitX=0.2;exitY=1;entryX=0.5;entryY=0;")
    p.edge(lane, models, "returns", "exitX=0.73;exitY=1;entryX=0.5;entryY=0;")
    p.edge(lane, cbl, "progress", "dashed=1;exitX=0.95;exitY=1;entryX=0.5;entryY=0;")
    # cli -> core/models go round the right-hand gutter, not through the scrapers
    gx = 1430
    p.edge(cli, core, "BrowserManager, auth, exceptions", "exitX=1;exitY=0.85;entryX=0.8;entryY=0;",
           points=[(gx, 232), (gx, 600), (648, 600)])
    p.edge(cli, models, "schema command", "dashed=1;exitX=1;exitY=0.95;entryX=0.8;entryY=0;",
           points=[(gx + 20, 244), (gx + 20, 615), (1094, 615)])

    pw = p.box("playwright", f"<b>Playwright + Chromium / Firefox / WebKit</b><br>{small}external browser process</font>", 40, 940, 300, 60, node_style("external"))
    li = p.box("linkedin", f"<b>linkedin.com</b><br>{small}authenticated pages + guest job-search fragment endpoint</font>", 400, 940, 380, 60, node_style("external"))
    files = p.box("files", f"<b>Local files</b><br>{small}.env (LINKEDIN_EMAIL / PASSWORD)<br>linkedin_session.json · ~/.config/linkedin-scraper/session.json<br>--search-file JSON</font>", 830, 940, 420, 70, node_style("external"))
    p.edge(core, pw, "", "exitX=0.2;exitY=1;entryX=0.5;entryY=0;")
    p.edge(pw, li, "HTTPS")
    p.edge(core, files, "session / .env", "dashed=1;exitX=0.9;exitY=1;entryX=0.3;entryY=0;")
    return p


# --------------------------------------------------------------------------
# Page 2: module dependency graph (AST)
# --------------------------------------------------------------------------
LAYER_ORDER = ["entry", "cli", "scrapers", "callbacks", "models", "core"]


def reexport_only(m: ModuleInfo) -> bool:
    if m.path.name != "__init__.py":
        return False
    return all(isinstance(n, (ast.Import, ast.ImportFrom, ast.Assign, ast.Expr)) for n in m.tree.body) and not m.classes and not m.functions


def page_modules(mods: Dict[str, ModuleInfo]) -> Page:
    p = Page("2 Module dependencies", 2000, 1300)
    title(p, "Module dependency graph (generated from imports)",
          "One box per module, with LOC. An edge A → B means A imports from B. Imports through a package __init__ are resolved to the defining submodule.")
    by_layer: Dict[str, List[str]] = defaultdict(list)
    for name in sorted(mods):
        by_layer[layer_of(name)].append(name)

    W, H, GAP = 210, 54, 16
    cell_of: Dict[str, str] = {}
    # Two rows; each lower lane sits under the upper lane that depends on it most.
    placement = {"entry": (0, 20), "cli": (0, 300), "scrapers": (0, 820),
                 "callbacks": (1, 20), "models": (1, 300), "core": (1, 820)}
    row_y = {0: 80}
    row_h = {0: 0, 1: 0}
    lanes = {}
    for layer, (row, x) in placement.items():
        names = by_layer.get(layer, [])
        cols = 1 if len(names) <= 5 else 2
        per_col = (len(names) + cols - 1) // cols
        lanes[layer] = (row, x, cols, per_col, names)
        row_h[row] = max(row_h[row], 36 + per_col * (H + GAP) + GAP)
    row_y[1] = row_y[0] + row_h[0] + 160
    for layer, (row, x, cols, per_col, names) in lanes.items():
        lw = cols * (W + GAP) + GAP
        lh = 36 + per_col * (H + GAP) + GAP
        label = {"entry": "package entry", "callbacks": "callbacks"}.get(layer, f"{layer}/")
        lane = p.box(f"lane_{layer}", label, x, row_y[row], lw, lh, lane_style(layer))
        for i, name in enumerate(names):
            c, rr = divmod(i, per_col)
            short = name.replace(f"{PKG}.", "") if name != PKG else PKG
            mi = mods[name]
            sub = f"{mi.loc} LOC"
            if mi.third_party:
                sub += " · " + ", ".join(sorted(mi.third_party))
            if reexport_only(mi):
                sub += " · re-exports only"
            cell_of[name] = p.box(
                f"m_{short}",
                f"<b>{esc(short)}</b><br><font style='font-size:9px'>{esc(sub)}</font>",
                GAP + c * (W + GAP), 36 + rr * (H + GAP), W, H,
                node_style(layer, "fontSize=11;" + ("dashed=1;" if reexport_only(mi) else "")), parent=lane,
            )

    for name in sorted(mods):
        if reexport_only(mods[name]):
            continue  # a package __init__ that only re-exports adds edges but no dependency
        fill, stroke = LAYER_COLORS[layer_of(name)]
        for dep in sorted(mods[name].imports):
            p.edge(cell_of[name], cell_of[dep], "",
                   f"edgeStyle=none;strokeColor={stroke};opacity=55;endSize=6;")
    p.box("legend", "Dashed boxes are package <b>__init__</b> modules that only re-export names; their outgoing edges are omitted. "
          "Imports that go through them are drawn to the module that defines the name.",
          1360, 80, 300, 110, NOTE)
    return p


# --------------------------------------------------------------------------
# Page 3: class diagram (AST)
# --------------------------------------------------------------------------
def uml(p: Page, c: ClassInfo, x, y, layer, parent="1", w=230) -> str:
    stereo = "«dataclass»<br>" if c.is_dataclass else ""
    if any(b == "BaseModel" for b in c.bases):
        stereo = "«pydantic»<br>"
    head = f"<font style='font-size:9px'>{stereo}</font><b>{esc(c.name)}</b><br><font style='font-size:9px'>{esc(c.module.replace(PKG + '.', ''))}</font>"
    lines: List[str] = []
    if c.fields:
        shown = c.fields[:8]
        lines += [f"{esc(n)}: {esc(t if len(t) < 28 else t[:25] + '…')}" for n, t in shown]
        if len(c.fields) > 8:
            lines.append(f"… +{len(c.fields) - 8} fields")
        lines.append("—")
    pub = [m for m in c.public]
    lines += [f"+ {esc(m)}()" for m in pub[:12]]
    if len(pub) > 12:
        lines.append(f"+ … {len(pub) - 12} more")
    if c.private:
        lines.append(f"<i>{len(c.private)} private helpers</i>")
    body = "<br>".join(lines)
    label = f"{head}<hr size='1'><div style='text-align:left;font-size:10px'>{body}</div>"
    h = 48 + 13 * max(1, len(lines))
    return p.box(f"c_{c.name}", label, x, y, w, h, node_style(layer, "verticalAlign=top;spacingTop=4;"), parent=parent)


def uml_height(c: ClassInfo) -> int:
    n = (min(len(c.fields), 8) + (1 if len(c.fields) > 8 else 0) + (1 if c.fields else 0)
         + min(len(c.public), 12) + (1 if len(c.public) > 12 else 0) + (1 if c.private else 0))
    return 48 + 13 * max(1, n)


def page_classes(mods: Dict[str, ModuleInfo]) -> Page:
    p = Page("3 Classes", 2400, 1900)
    title(p, "Class diagram (generated)",
          "Hollow arrow: inherits. Filled diamond: contains (a pydantic field typed as another model). Dashed: the entry method returns this. Private methods are collapsed to a count.")
    classes = {c.name: c for m in mods.values() for c in m.classes}
    cell: Dict[str, str] = {}
    inherit = "endArrow=block;endFill=0;endSize=12;"

    # Row A: callbacks (left) · BaseScraper (centre) · BrowserManager + exceptions (right)
    yA = 80
    cell["ProgressCallback"] = uml(p, classes["ProgressCallback"], 280, yA, "callbacks", w=200)
    cbs = sorted([c for c in classes.values() if "ProgressCallback" in c.bases], key=lambda c: c.name)
    for i, c in enumerate(cbs):
        cell[c.name] = uml(p, c, 20 + i * 148, yA + 170, "callbacks", w=140)
        p.edge(cell[c.name], cell["ProgressCallback"], "", inherit + "exitX=0.5;exitY=0;entryX=0.5;entryY=1;")

    cell["BaseScraper"] = uml(p, classes["BaseScraper"], 800, yA, "scrapers", w=260)
    cell["BrowserManager"] = uml(p, classes["BrowserManager"], 1110, yA, "core", w=220)
    p.edge(cell["BaseScraper"], cell["ProgressCallback"], "self.callback", "dashed=1;endArrow=open;exitX=0;exitY=0.3;entryX=1;entryY=0.5;")
    p.edge(cell["BaseScraper"], cell["BrowserManager"], "self.page ← browser.page", "dashed=1;endArrow=open;exitX=1;exitY=0.3;entryX=0;entryY=0.3;")

    ex_root = classes["LinkedInScraperException"]
    cell[ex_root.name] = uml(p, ex_root, 1720, yA, "core", w=220)
    exs = sorted([c for c in classes.values() if "LinkedInScraperException" in c.bases], key=lambda c: c.name)
    for i, c in enumerate(exs):
        cell[c.name] = uml(p, c, 1370 + i * 155, yA + 130, "core", w=145)
        p.edge(cell[c.name], cell[ex_root.name], "", inherit + "exitX=0.5;exitY=0;entryX=0.5;entryY=1;")
    cell["CliUsageError"] = uml(p, classes["CliUsageError"], 1370, yA + 270, "cli", w=200)
    cell["AuthSource"] = uml(p, classes["AuthSource"], 1600, yA + 270, "cli", w=200)

    # Row B: scrapers, ordered so each sits above the model it returns
    order = ["CompanyPostsScraper", "CompanyScraper", "JobSearchScraper", "JobScraper", "PersonScraper", "JobFeedScraper"]
    subs = {c.name: c for c in classes.values() if "BaseScraper" in c.bases}
    order = [n for n in order if n in subs] + sorted(set(subs) - set(order))
    yB = 560
    col_x = {}
    for i, n in enumerate(order):
        col_x[n] = 20 + i * 290
        cell[n] = uml(p, subs[n], col_x[n], yB, "scrapers", w=250)
        p.edge(cell[n], cell["BaseScraper"], "", inherit + "exitX=0.5;exitY=0;entryX=0.5;entryY=1;")

    # Feed dataclasses to the right of JobFeedScraper
    fx = col_x.get("JobFeedScraper", 1470) + 300
    cell["FeedResult"] = uml(p, classes["FeedResult"], fx, yB, "scrapers", w=230)
    cell["FeedCard"] = uml(p, classes["FeedCard"], fx + 250, yB, "scrapers", w=230)
    cell["SavedSearch"] = uml(p, classes["SavedSearch"], fx + 250, yB + 200, "scrapers", w=230)
    p.edge(cell["FeedResult"], cell["FeedCard"], "items built from", "dashed=1;")
    p.edge(cell["JobFeedScraper"], cell["SavedSearch"], "collect(searches)", "dashed=1;exitX=1;exitY=0.85;entryX=0;entryY=0.5;",
           points=[(fx - 25, yB + 75), (fx - 25, yB + 250)])
    p.edge(cell["JobFeedScraper"], cell["JobScraper"], "detail_scraper", "dashed=1;endArrow=open;exitX=0.5;exitY=0;entryX=0.5;entryY=0;",
           points=[(col_x["JobFeedScraper"] + 125, yB - 30), (col_x["JobScraper"] + 125, yB - 30)])

    # Row C: top-level models under their scraper; Row D: contained models under their parent
    model_classes = {c.name: c for c in classes.values() if "BaseModel" in c.bases}
    contained = set()
    for c in model_classes.values():
        for _, ann in c.fields:
            for other in model_classes:
                if other != c.name and re.search(rf"\b{other}\b", ann):
                    contained.add(other)
    tops = [n for n in model_classes if n not in contained]
    produced = {}
    for n in order:
        for meth in ("scrape", "search", "collect"):
            ret = subs[n].returns.get(meth, "")
            for t in tops:
                if re.search(rf"\b{t}\b", ret):
                    produced[t] = (n, meth, ret)
    yC = yB + max(uml_height(subs[n]) for n in order) + 90
    used_x = []
    for t in sorted(tops):
        if t in produced:
            x = col_x[produced[t][0]]
        else:  # e.g. JobFeedItem: the JSON schema for feed items, not returned by a scraper
            x = col_x.get("JobFeedScraper", 1470)
        cell[t] = uml(p, model_classes[t], x, yC, "models", w=250)
        used_x.append(x)
        if t in produced:
            n, meth, ret = produced[t]
            p.edge(cell[n], cell[t], f"{meth}() → {esc(ret)}", "dashed=1;exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
    p.edge(cell["FeedResult"], cell["JobFeedItem"], "items match schema", "dashed=1;dashPattern=2 4;exitX=0.5;exitY=1;entryX=1;entryY=0.3;") if "JobFeedItem" in cell else None

    yD = yC + max(uml_height(model_classes[t]) for t in tops) + 90
    parent_of = {}
    for c in model_classes.values():
        for _, ann in c.fields:
            for other in contained:
                if other != c.name and re.search(rf"\b{other}\b", ann):
                    parent_of.setdefault(other, c.name)
    by_parent = defaultdict(list)
    for child, parent in parent_of.items():
        by_parent[parent].append(child)
    x_cursor = 20
    for parent in sorted(by_parent, key=lambda n: col_x.get(produced.get(n, ("",))[0], 0)):
        kids = sorted(by_parent[parent])
        start_x = max(x_cursor, col_x.get(produced.get(parent, ("",))[0], 20) - (len(kids) - 1) * 110)
        for i, k in enumerate(kids):
            cell[k] = uml(p, model_classes[k], start_x + i * 220, yD, "models", w=205)
            p.edge(cell[parent], cell[k], "", "endArrow=none;startArrow=diamondThin;startFill=1;startSize=14;exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
        x_cursor = start_x + len(kids) * 220 + 40
    return p


# --------------------------------------------------------------------------
# Page 4: CLI runtime flow (hand-laid; verified against code by verify())
# --------------------------------------------------------------------------
def chain(p: Page, steps, x, y, w=260, h=50, gap=30, style=None) -> List[str]:
    ids = []
    for i, (hint, label, st) in enumerate(steps):
        ids.append(p.box(hint, label, x, y + i * (h + gap), w, h, st or style))
        if i:
            p.edge(ids[i - 1], ids[i])
    return ids


def page_cli_flow() -> Page:
    p = Page("4 CLI runtime flow", 2000, 1500)
    title(p, "CLI request lifecycle: argv → JSON on stdout + exit code",
          "cli/__init__.py:main → cli/runner.py:run_command. stdout carries only the JSON result; everything else goes to stderr.")
    cli, core, scr, mdl = (node_style(k) for k in ("cli", "core", "scrapers", "models"))

    entry = chain(p, [
        ("argv", "<b>linkedin-scraper &lt;cmd&gt; …</b><br>console script → cli_entry()", TERMINAL),
        ("main", "<b>main(argv)</b><br>build_parser().parse_args()<br><font style='font-size:9px'>feed ⇒ args.json_error = True</font>", cli),
        ("run", "<b>asyncio.run(run_command(args))</b><br><font style='font-size:9px'>env/cwd/home, browser_factory, scraper_factories, auth_funcs injectable (tests)</font>", cli),
    ], 780, 70, w=320, h=56)
    dec = p.box("dispatch", "args.command?", 850, 330, 180, 90, DECISION)
    p.edge(entry[-1], dec)

    # schema
    sch = chain(p, [
        ("schema", "<b>schema</b><br>_SCHEMA_MODELS[model]<br>.model_json_schema()", mdl),
        ("schema_out", "write_json_output → exit 0<br><font style='font-size:9px'>no browser, no auth</font>", TERMINAL),
    ], 20, 470, w=230)
    p.edge(dec, sch[0], "schema")

    # auth
    au = chain(p, [
        ("auth_dec", "<b>_run_auth</b><br>auth_command?", cli),
        ("status", "<b>status</b>: resolve_auth_source<br>none → {logged_in:false} exit 3", cli),
        ("status_b", "BrowserManager → load_session + is_logged_in<br>or login_with_cookie", core),
        ("status_o", "JSON {logged_in, auth_source (cookie redacted), url}<br>exit 0 or 3", TERMINAL),
    ], 280, 470, w=300, h=56)
    p.edge(dec, au[0], "auth")
    lg = chain(p, [
        ("login", "<b>login</b>: default_session_save_path<br>(--session › $LINKEDIN_SESSION_PATH › ./linkedin_session.json)", cli),
        ("login_b", "BrowserManager (headed if --manual)<br>--cookie → login_with_cookie<br>--env → login_with_credentials<br>else → wait_for_manual_login", core),
        ("login_s", "browser.save_session(path)<br>JSON {logged_in, mode, saved_session} exit 0", TERMINAL),
    ], 280, 830, w=300, h=70)
    p.edge(au[0], lg[0], "login", "exitX=0;exitY=0.5;entryX=0;entryY=0.5;")

    # feed
    fd = p.box("feed", "<b>feed</b> → _run_feed<br><font style='font-size:9px'>see page 5</font>", 620, 470, 200, 56, scr)
    p.edge(dec, fd, "feed")

    # scrape commands
    sc = chain(p, [
        ("validate", "<b>validate_target_url</b><br>person/company/posts/job<br><font style='font-size:9px'>bad URL ⇒ CliUsageError before Playwright starts</font>", cli),
        ("resolve", "<b>resolve_auth_source</b><br><font style='font-size:9px'>none ⇒ AuthenticationError</font>", cli),
        ("browser", "<b>async with BrowserManager(**_browser_kwargs)</b><br><font style='font-size:9px'>headless unless --headed; --engine; stealth unless --no-stealth</font>", core),
        ("apply", "<b>_apply_auth</b><br>session ⇒ load_session · cookie ⇒ login_with_cookie", core),
        ("scrape", "<b>scrapers[cmd](page, callback).scrape(url)</b><br><font style='font-size:9px'>jobs: JobSearchScraper.search(); --details ⇒ JobScraper per URL<br>callback: StderrProgressCallback if -v else SilentCallback</font>", scr),
        ("todict", "model.to_dict()", mdl),
        ("write", "<b>write_json_output</b>(result, -o, --compact) → exit 0", TERMINAL),
    ], 860, 470, w=360, h=62)
    p.edge(dec, sc[0], "person · company · posts · job · jobs")

    # error path
    er = chain(p, [
        ("except", "<b>any exception</b> escapes run_command", ERROR),
        ("classify", "<b>classify_error(exc)</b> → (code, {error_type, message, hint})", cli),
        ("emit", "stderr: JSON if --json-error (always for feed)<br>else format_error_text", TERMINAL),
    ], 1300, 470, w=320, h=56)
    p.edge(sc[4], er[0], "raises", "dashed=1;strokeColor=#b85450;exitX=1;exitY=0.5;entryX=0;entryY=0.5;", points=[(1260, 870), (1260, 498)])

    p.box("exitcodes", "<b>Exit codes (cli/errors.py)</b><br>0 OK · 1 other error · 2 usage (CliUsageError)<br>3 AuthenticationError · 4 RateLimitError<br>5 ProfileNotFound / ElementNotFound<br>6 NetworkError (incl. missing Playwright browser)<br>7 ScrapingError · 8 partial feed result<br>130 KeyboardInterrupt",
          1300, 760, 320, 150, NOTE)
    p.box("precedence", "<b>Auth source precedence (cli/session.py)</b><br>1 --session FILE (must exist)<br>2 $LINKEDIN_SESSION_PATH (must exist)<br>3 --cookie LI_AT<br>4 $LINKEDIN_LI_AT<br>5 ./linkedin_session.json<br>6 ~/.config/linkedin-scraper/session.json",
          1660, 470, 300, 150, NOTE)
    return p


# --------------------------------------------------------------------------
# Page 5: job feed pipeline (hand-laid)
# --------------------------------------------------------------------------
def page_feed() -> Page:
    p = Page("5 Job feed pipeline", 2000, 1600)
    title(p, "feed: multi-search, time-windowed job collection",
          "cli/runner.py:_run_feed → scrapers/job_feed.py:JobFeedScraper.collect. Uses LinkedIn's guest search fragment endpoint, sorted newest first.")
    cli, core, scr = (node_style(k) for k in ("cli", "core", "scrapers"))

    prep = chain(p, [
        ("parse", "<b>_parse_feed_searches</b><br>--search → parse_search_spec('KW@LOC')<br>--search-file → load_saved_searches(JSON)<br>dedupe on (keywords, location)", cli),
        ("cutoff", "<b>resolve_cutoff</b><br>--since ISO › --since-hours › --since-days › default 24h", cli),
        ("auth", "resolve_auth_source → BrowserManager → _apply_auth", core),
        ("build", "JobScraper (detail) + JobFeedScraper(detail_scraper=…)", scr),
    ], 20, 80, w=330, h=70)

    loop_s = p.box("for_search", "<b>for search in searches</b>", 440, 80, 280, 50, scr)
    p.edge(prep[-1], loop_s, "", "exitX=1;exitY=0.5;entryX=0;entryY=0.5;", points=[(390, 395), (390, 105)])
    guards = p.box("guards", "<b>guards</b> (checked before every page)<br>page_index ≥ max_pages ⇒ stop search (cap)<br>deadline passed ⇒ reason=timeout, stop all<br>len(collected) ≥ max_results ⇒ reason=max-results",
                   420, 170, 320, 100, HEX)
    p.edge(loop_s, guards)
    fetch = chain(p, [
        ("url", "<b>build_search_url</b><br>keywords, location, start, sortBy=DD, f_TPR=r&lt;window s&gt;", scr),
        ("fetch", "<b>_fetch_page</b> (page.goto + content)<br><font style='font-size:9px'>failure ⇒ ScrapingError (or timeout)</font>", core),
        ("blocked", "<b>_check_blocked</b> on page.url<br>login/authwall/checkpoint ⇒ AuthenticationError", scr),
        ("parse_frag", "<b>parse_search_fragment</b> (lxml)<br>li[data-entity-urn] → FeedCard(job_id, title, company, location,<br>posted_at from &lt;time datetime&gt;, else relative label)", scr),
    ], 410, 310, w=340, h=70)
    p.edge(guards, fetch[0], "ok")

    empty = p.box("empty", "<b>no cards?</b><br>_scan_blocked_text ⇒ Auth / RateLimitError<br>_classify_empty_response ⇒ ScrapingError if large page<br>else this search is done",
                  840, 590, 330, 90, ERROR)
    p.edge(fetch[-1], empty, "0 cards", "dashed=1;exitX=1;exitY=0.5;entryX=0;entryY=0.5;")

    per_card = chain(p, [
        ("card", "<b>for card in cards</b><br>older than cutoff ⇒ skip<br>already collected ⇒ _merge_card", scr),
        ("detail", "<b>detail_scraper.scrape(card.url)</b><br>fills description (+ missing title/company/location)<br><font style='font-size:9px'>RateLimit/Auth re-raised; other errors ⇒ warning</font>", scr),
        ("next", "<b>search finished?</b><br>whole page older than cutoff · no new ids · 0 raw cards<br><font style='font-size:9px'>else start += raw_count, sleep page_delay</font>", HEX),
    ], 400, 730, w=360, h=80)
    p.edge(fetch[-1], per_card[0], "cards")
    p.edge(per_card[-1], guards, "no: next page", "exitX=1;exitY=0.3;entryX=1;entryY=0.5;dashed=1;",
           points=[(800, 914), (800, 220)])

    fin = chain(p, [
        ("allfail", "≥3 detail attempts and all failed ⇒ ScrapingError", ERROR),
        ("finalize", "<b>finalize_items</b>: dedupe by job id, sort newest first, flat dicts", scr),
        ("result", "<b>FeedResult</b>(items, reason, warnings, pages_fetched, search_count)", scr),
        ("emit", "stderr: {warning} per warning<br>stdout: items JSON<br>reason set ⇒ stderr {partial, reason, count}, exit 8; else exit 0", TERMINAL),
    ], 900, 920, w=380, h=60, gap=30)
    p.edge(per_card[-1], fin[0], "yes, and no searches left", "exitX=1;exitY=0.75;entryX=0;entryY=0.5;")
    p.edge(per_card[-1], loop_s, "yes: next search", "dashed=1;exitX=0;exitY=0.5;entryX=0;entryY=0.8;",
           points=[(380, 930), (380, 120)])

    p.box("why", "<b>Why the guest endpoint</b> (module docstring)<br>· honours the location filter<br>· exposes absolute dates via &lt;time datetime&gt;<br>· offset paging (start=), recency (f_TPR=), date sort (sortBy=DD)<br><br><b>Date semantics</b>: postedAt is the original post date (end of day UTC), so a repost does not re-enter the window.",
          1200, 80, 380, 200, NOTE)
    return p


# --------------------------------------------------------------------------
# Page 6: tests and findings (AST + manifest checks)
# --------------------------------------------------------------------------
def declared_requirements() -> Dict[str, Set[str]]:
    out: Dict[str, Set[str]] = {}
    req = ROOT / "requirements.txt"
    if req.exists():
        out["requirements.txt"] = {
            re.split(r"[<>=!~\[ ]", ln.strip())[0].lower()
            for ln in req.read_text().splitlines() if ln.strip() and not ln.startswith("#")
        }
    pp = ROOT / "pyproject.toml"
    if pp.exists():
        m = re.search(r"^dependencies\s*=\s*\[(.*?)\]", pp.read_text(), re.S | re.M)
        if m:
            out["pyproject.toml"] = {re.split(r"[<>=!~\[ ]", s)[0].lower() for s in re.findall(r'"([^"]+)"', m.group(1))}
    return out


def browser_tests_unmarked(t: ModuleInfo) -> int:
    """Test functions that start a browser (fixture or BrowserManager()) without @pytest.mark.integration."""
    n = 0
    for node in t.tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.name.startswith("test_"):
            continue
        if any("integration" in ast.unparse(d) for d in node.decorator_list):
            continue
        uses_fixture = any(a.arg in ("browser", "browser_with_session") for a in node.args.args)
        constructs = any(isinstance(x, ast.Call) and ast.unparse(x.func).endswith("BrowserManager") for x in ast.walk(node))
        n += uses_fixture or constructs
    return n


IMPORT_NAME = {"python-dotenv": "dotenv", "psycopg2-binary": "psycopg2", "pyyaml": "yaml"}


def page_tests(mods: Dict[str, ModuleInfo], tests: Dict[str, ModuleInfo]) -> Page:
    p = Page("6 Tests and findings", 2000, 1400)
    title(p, "Test coverage map and scan findings (generated)",
          "Edge = test file imports from module (resolved through package re-exports). Integration-marked counts come from @pytest.mark.integration.")
    # Modules column
    names = sorted(mods)
    mod_cell = {}
    for i, n in enumerate(names):
        short = n.replace(PKG + ".", "") if n != PKG else PKG
        hit = sum(1 for t in tests.values() if n in t.imports)
        style = node_style(layer_of(n), "fontSize=10;" + ("" if hit else "dashed=1;fontColor=#999999;"))
        mod_cell[n] = p.box(f"tm_{short}", f"{esc(short)} <font style='font-size:9px'>({hit} test files)</font>", 760, 80 + i * 34, 280, 28, style)
    browser_unmarked: List[str] = []
    for i, (tn, t) in enumerate(sorted(tests.items())):
        src = t.path.read_text()
        n_tests = len(re.findall(r"^\s*(?:async\s+)?def test_", src, re.M))
        n_int = len(re.findall(r"@pytest\.mark\.integration", src))
        n_browser = browser_tests_unmarked(t)
        if n_browser:
            browser_unmarked.append(f"{t.path.name} ({n_browser})")
        label = f"<b>{esc(t.path.name)}</b> <font style='font-size:9px'>{n_tests} tests" + (f", {n_int} integration" if n_int else "") + (f", <font color='#b85450'>{n_browser} launch a browser unmarked</font>" if n_browser else "") + "</font>"
        tid = p.box(f"t_{t.path.stem}", label, 20, 80 + i * 44, 300, 34, node_style("tests", "fontSize=10;align=left;spacingLeft=6;"))
        for dep in sorted(t.imports):
            if dep in mod_cell:
                p.edge(tid, mod_cell[dep], "", f"edgeStyle=none;opacity=40;endSize=5;strokeColor={LAYER_COLORS[layer_of(dep)][1]};")

    # Findings
    used = set().union(*(m.third_party for m in mods.values()))
    lines = []
    for manifest, deps in declared_requirements().items():
        unused = sorted(d for d in deps if IMPORT_NAME.get(d, d).replace("-", "_") not in used)
        if unused:
            lines.append(f"<b>{manifest}</b> declares, never imported by the package: {', '.join(unused)}")
    big = sorted(mods.values(), key=lambda m: -m.loc)[:4]
    total = sum(m.loc for m in mods.values())
    lines.append("<b>Largest modules</b>: " + ", ".join(f"{m.name.replace(PKG + '.', '')} {m.loc}" for m in big) + f" (of {total} package LOC)")
    untested = [n.replace(PKG + ".", "") for n in names if not any(n in t.imports for t in tests.values()) and not mods[n].path.name == "__init__.py"]
    if untested:
        lines.append("<b>No test file imports</b>: " + ", ".join(untested))
    if browser_unmarked:
        lines.append("<b>Tests that launch a real browser but are not marked integration</b> "
                     "(so <code>-m 'not integration'</code> still needs Playwright's Chromium): " + ", ".join(browser_unmarked))
    lines.append("<b>Third-party imports</b>: " + ", ".join(sorted(used)))
    p.box("findings", "<b>Scan findings</b><br><br>" + "<br><br>".join(lines), 1120, 80, 520, 420, NOTE)
    return p


# --------------------------------------------------------------------------
# Verification: hand-laid pages must name things that still exist
# --------------------------------------------------------------------------
REQUIRED_SYMBOLS = {
    "linkedin_scraper.cli": ["main", "cli_entry"],
    "linkedin_scraper.cli.runner": ["run_command", "_run_auth", "_run_feed", "_apply_auth", "_browser_kwargs", "_parse_feed_searches", "write_json_output"],
    "linkedin_scraper.cli.session": ["resolve_auth_source", "default_session_save_path", "validate_target_url"],
    "linkedin_scraper.cli.errors": ["classify_error", "format_error_text"],
    "linkedin_scraper.scrapers.job_feed": ["parse_search_spec", "load_saved_searches", "resolve_cutoff", "build_search_url", "parse_search_fragment", "_merge_card", "finalize_items", "JobFeedScraper", "FeedResult", "FeedCard", "SavedSearch"],
    "linkedin_scraper.core.auth": ["login_with_cookie", "login_with_credentials", "wait_for_manual_login", "is_logged_in"],
    "linkedin_scraper.core.browser": ["BrowserManager"],
}
REQUIRED_METHODS = {"JobFeedScraper": ["collect", "_fetch_page", "_check_blocked", "_scan_blocked_text", "_classify_empty_response"],
                    "BrowserManager": ["load_session", "save_session"]}


def verify(mods: Dict[str, ModuleInfo], doc: ET.Element) -> List[str]:
    problems = []
    for mod, syms in REQUIRED_SYMBOLS.items():
        if mod not in mods:
            problems.append(f"missing module {mod}")
            continue
        defined = set(mods[mod].functions) | {c.name for c in mods[mod].classes}
        problems += [f"{mod}.{s} no longer defined" for s in syms if s not in defined]
    classes = {c.name: c for m in mods.values() for c in m.classes}
    for cls, meths in REQUIRED_METHODS.items():
        src = ast.unparse(next(n for m in mods.values() for n in m.tree.body if isinstance(n, ast.ClassDef) and n.name == cls))
        problems += [f"{cls}.{m} no longer referenced" for m in meths if m not in src]
    for diagram in doc.iter("diagram"):
        ids = {c.get("id") for c in diagram.iter("mxCell")}
        for c in diagram.iter("mxCell"):
            if c.get("edge") == "1" and (c.get("source") not in ids or c.get("target") not in ids):
                problems.append(f"dangling edge {c.get('id')} on {diagram.get('name')}")
            if c.get("parent") not in ids and c.get("id") != "0":
                problems.append(f"orphan cell {c.get('id')} on {diagram.get('name')}")
    return problems


def main() -> int:
    pkg_paths = sorted((ROOT / PKG).rglob("*.py"))
    test_paths = sorted((ROOT / "tests").glob("test_*.py"))
    mods = scan(pkg_paths)
    # Scan tests with the package so their imports resolve through re-exports.
    combined = scan(pkg_paths + test_paths)
    tests = {k: v for k, v in combined.items() if k.startswith("tests.")}

    doc = ET.Element("mxfile", host="gen_drawio.py", type="device")
    pages = [page_overview(mods), page_modules(mods), page_classes(mods), page_cli_flow(), page_feed(), page_tests(mods, tests)]
    for pg in pages:
        doc.append(pg.diagram)

    problems = verify(mods, doc)
    if problems:
        print("verification failed:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1

    ET.indent(doc, space="  ")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(ET.tostring(doc, encoding="unicode") + "\n", encoding="utf-8")
    n_cells = sum(1 for _ in doc.iter("mxCell"))
    print(f"wrote {OUT.relative_to(ROOT)}: {len(pages)} pages, {len(mods)} modules, {n_cells} cells")
    return 0


if __name__ == "__main__":
    sys.exit(main())
