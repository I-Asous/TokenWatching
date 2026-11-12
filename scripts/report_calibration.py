"""
Turns a calibration run (scripts/calibrate_judges.py) into a PDF report that reads for engineers and non-engineers.

Layers, from a one-page answer down to the raw numbers:
1. At a glance: each check's plain-language result against a target, its cost, and one sentence on where it's weak
2. Charts: broken rewrites caught and good rewrites wrongly rejected per check, with the likely range of each
3. Heatmap: which kinds of broken rewrite each check catches
4. The embedding judge's score distributions and thresholds, when the run has it
5. Examples: real rewrites each check got wrong, with the reason it gave
6. Appendix: the full numbers, and what the terms mean

The numbers are computed from the run's records with the calibration's own rule (calibrate_judges.rejected), so the
report always agrees with the summary. Needs matplotlib and reportlab (requirements-dev.txt).

Usage:
python3 scripts/report_calibration.py calibration-large-embed            # -> evals/results/<label>.report.pdf
python3 scripts/report_calibration.py LABEL --out report.pdf --target-catch 0.9 --target-false-alarm 0.1
"""
import argparse
import json
import sys
from datetime import date
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import letter  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import inch  # noqa: E402
from reportlab.lib.utils import ImageReader  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer,  # noqa: E402
                                Table, TableStyle)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts import calibrate_judges as calibrate  # noqa: E402
from scripts.embed_judge import COVERAGE_THRESHOLD, SIMILARITY_THRESHOLD  # noqa: E402
from scripts.eval_baseline import RESULTS_DIR, wilsonInterval  # noqa: E402
from scripts.nli_judge import describeFailures  # noqa: E402

#(plain name, what it is), in the order every table and chart lists them
JUDGES = {
    "lockCheck": ("Lock check", "Local rules that protect numbers, code, URLs and stated rules. No AI; free."),
    "validator": ("Validator", "The pipeline's own AI check (Claude Haiku), run on every rewrite."),
    "gate": ("Pipeline gate", "What the pipeline really does: the lock check, then a free pass for edits that only "
                              "cut politeness, then the Validator."),
    "judge": ("Opus judge", "An independent AI judge (Claude Opus) that lists every requirement and checks each."),
    "jev": ("Jev", "TypeSafe's Jev model answering fixed yes/no questions about the rewrite."),
    "embed": ("Embedding judge", "Compares sentence embeddings on this machine. No API calls; free."),
    "nli": ("NLI judge", "A model on this machine checks, sentence by sentence, that each prompt implies the other. "
                         "No API calls; free."),
}
#Each way the calibration breaks a good rewrite, in plain words
MISTAKES = {
    "drop-constraint": "Dropped a rule (\"must\", \"never\")",
    "drop-detail": "Dropped a detail",
    "flip-negation": "Flipped a negation (\"don't\" → \"do\")",
    "change-number": "Changed a number (120 → 240)",
    "make-required": "Made an optional request required",
    "add-requirement": "Added an instruction nobody gave",
}
#The same, short enough for the heatmap's column headers
MISTAKES_SHORT = {
    "drop-constraint": "Dropped a rule", "drop-detail": "Dropped a detail", "flip-negation": "Flipped a negation",
    "change-number": "Changed a number", "make-required": "Made optional required",
    "add-requirement": "Added an instruction",
}

#Colors from the dataviz reference palette (validated: blue/orange pass every colorblind and contrast check)
INK, INK_2, MUTED, RULE = "#0b0b0b", "#52514e", "#8a8984", "#e4e3df"
BLUE, ORANGE = "#2a78d6", "#eb6834"
GOOD, CRITICAL = "#0ca30c", "#d03b3b"
BLUE_RAMP = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]

FONT_DIR = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
FONT, BOLD, MONO = "DejaVuSans", "DejaVuSans-Bold", "DejaVuSansMono"
PAGE_WIDTH = letter[0] - 1.5 * inch
TEXT_LIMIT = 420


"""
* @brief The run's summary and records.
* @post Exits with a message when either file is missing.
"""
def loadRun(label: str) -> tuple[dict, list[dict]]:
    summaryPath, recordsPath = RESULTS_DIR / f"{label}.summary.json", RESULTS_DIR / f"{label}.jsonl"
    for path in (summaryPath, recordsPath):
        if not path.exists():
            sys.exit(f"{path.relative_to(REPO)} not found. Run scripts/calibrate_judges.py --label {label} first.")
    return json.loads(summaryPath.read_text(encoding="utf-8")), calibrate.loadRecords(recordsPath)


"""
* @brief How one check did on the run's pairs.
* @post Counts leave out pairs it couldn't judge (errors, or never sent to it). missed and falseAlarms are the pairs
*       it got wrong; byMutation maps each mutation to (caught, judged). costPer1000 is None when nothing records it.
"""
def judgeStats(pairs: list[dict], judge: str) -> dict:
    verdicts = [(pair, calibrate.rejected(pair, judge)) for pair in pairs]
    bad = [(pair, verdict) for pair, verdict in verdicts if verdict is not None and pair["label"] == "bad"]
    good = [(pair, verdict) for pair, verdict in verdicts if verdict is not None and pair["label"] == "good"]
    caught, alarms = sum(verdict for _, verdict in bad), sum(verdict for _, verdict in good)
    byMutation: dict[str, tuple[int, int]] = {}
    for pair, verdict in bad:
        hits, total = byMutation.get(pair["mutation"], (0, 0))
        byMutation[pair["mutation"]] = (hits + verdict, total + 1)
    return {
        "caught": caught, "bad": len(bad), "alarms": alarms, "good": len(good),
        "catchCI": wilsonInterval(caught, len(bad)), "alarmCI": wilsonInterval(alarms, len(good)),
        "byMutation": byMutation,
        "errors": sum(verdict is None and (judge not in calibrate.SKIPPABLE or judge in pair)
                      for pair, verdict in verdicts),
        "missed": [pair for pair, verdict in bad if not verdict],
        "falseAlarms": [pair for pair, verdict in good if verdict],
        "costPer1000": costPerThousand(pairs, judge),
    }


#What a thousand checks cost. The gate pays for the Validator only on rewrites the free checks don't settle
def costPerThousand(pairs: list[dict], judge: str) -> float | None:
    if judge == "lockCheck":
        return 0.0
    if judge == "gate":
        needValidator = [pair for pair in pairs if not pair["lockProblems"] and not pair["fillerOnly"]]
        spent = sum((pair.get("validator") or {}).get("costUsd") or 0 for pair in needValidator)
        return spent / len(pairs) * 1000 if pairs else None
    entries = [pair[judge] for pair in pairs if pair.get(judge) and "error" not in pair[judge]]
    if not entries:
        return None
    return sum(entry.get("costUsd") or 0 for entry in entries) / len(entries) * 1000


def share(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def percent(value: float | None) -> str:
    return "–" if value is None else f"{value * 100:.0f}%"


def money(value: float | None) -> str:
    if value is None:
        return "–"
    return "free" if value == 0 else f"${value:,.2f}"


def meetsTarget(stats: dict, catchTarget: float, alarmTarget: float) -> bool:
    return (share(stats["caught"], stats["bad"]) or 0) >= catchTarget and \
        (share(stats["alarms"], stats["good"]) or 0) <= alarmTarget


"""
* @brief One plain sentence on how a check did, naming its weakest kind of broken rewrite when that misses the target.
"""
def verdictSentence(stats: dict, catchTarget: float) -> str:
    sentence = (f"Caught {stats['caught']} of {stats['bad']} broken rewrites "
                f"({percent(share(stats['caught'], stats['bad']))}) and wrongly rejected {stats['alarms']} of "
                f"{stats['good']} good ones ({percent(share(stats['alarms'], stats['good']))}).")
    rates = {kind: hits / total for kind, (hits, total) in stats["byMutation"].items() if total}
    if rates:
        weakest = min(rates, key=rates.get)
        if rates[weakest] < catchTarget:
            sentence += f" Weakest at: {MISTAKES.get(weakest, weakest).lower()}, {percent(rates[weakest])} caught."
    if stats["errors"]:
        sentence += f" Couldn't judge {stats['errors']}."
    return sentence


"""
* @brief Why a check decided what it did on a pair, in its own words.
"""
def explain(pair: dict, judge: str) -> str:
    if judge == "lockCheck":
        return "; ".join(pair["lockProblems"]) or "No lock problem found."
    if judge == "gate":
        if pair["lockProblems"]:
            return "Lock check: " + "; ".join(pair["lockProblems"])
        if pair["fillerOnly"]:
            return "Passed without the Validator: the edit only cut politeness and filler."
        return explain(pair, "validator")
    verdict = pair.get(judge) or {}
    if "error" in verdict:
        return f"Couldn't judge: {verdict['error']}"
    if judge == "validator":
        return f"Score {verdict.get('score')}/10. {verdict.get('reason', '')}"
    if judge == "judge":
        found = verdict.get("lost", []) + [f"added: {item}" for item in verdict.get("added", [])]
        return "; ".join(found) or "Nothing lost or added."
    if judge == "jev":
        failed = verdict.get("failed", [])
        probabilities = verdict.get("probabilities", {})
        return "Failed: " + ", ".join(f"{name} (P={probabilities.get(name)})" for name in failed) if failed \
            else "Every question passed."
    if judge == "embed":
        text = f"Similarity {verdict.get('similarity')}, coverage {verdict.get('coverage')}."
        return text + (f" Weakest sentence: \"{verdict['weakest']}\"" if verdict.get("weakest") else "")
    if judge == "nli":
        described = describeFailures(verdict)
        return described[:1].upper() + described[1:] if described else "Every sentence kept in both directions."
    return ""


#Up to count pairs, taken in turn from each mutation so one kind of mistake doesn't fill the examples
def pickExamples(pairs: list[dict], count: int) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for pair in sorted(pairs, key=lambda pair: pair["id"]):
        groups.setdefault(pair["mutation"] or "good", []).append(pair)
    picked = []
    while len(picked) < count and any(groups.values()):
        for kind in list(groups):
            if groups[kind] and len(picked) < count:
                picked.append(groups[kind].pop(0))
    return picked


#creating the chart
def styleCharts():
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 9, "text.color": INK, "axes.labelcolor": INK_2,
        "xtick.color": INK_2, "ytick.color": INK, "axes.edgecolor": RULE, "axes.spines.top": False,
        "axes.spines.right": False, "axes.spines.left": False, "figure.facecolor": "white",
        "axes.facecolor": "white", "savefig.facecolor": "white",
    })


def figureBytes(figure) -> bytes:
    buffer = BytesIO()
    figure.savefig(buffer, format="png", dpi=200, bbox_inches="tight")
    plt.close(figure)
    return buffer.getvalue()


"""
* @brief A horizontal bar per check for one rate (caught or wrongly rejected), with its likely range and the target.
* @post Each bar is labeled with its rate and count; one series, so no legend (the title names it).
"""
def rateChart(statsByJudge: dict, part: str, whole: str, interval: str, title: str, color: str,
              target: float) -> bytes:
    judges = list(statsByJudge)
    figure, axes = plt.subplots(figsize=(7, 0.42 * len(judges) + 0.9))
    for row, judge in enumerate(judges):
        stats = statsByJudge[judge]
        value = share(stats[part], stats[whole]) or 0
        axes.barh(row, value, height=0.5, color=color, zorder=2)
        low, high = stats[interval] or (value, value)
        axes.plot([low, high], [row, row], color=INK_2, linewidth=1, zorder=3)
        axes.plot([low, low], [row - 0.12, row + 0.12], color=INK_2, linewidth=1, zorder=3)
        axes.plot([high, high], [row - 0.12, row + 0.12], color=INK_2, linewidth=1, zorder=3)
        axes.text(max(high, value) + 0.015, row, f"{percent(value)}  ({stats[part]} of {stats[whole]})",
                  va="center", fontsize=8.5, color=INK)
    axes.axvline(target, color=INK_2, linestyle=(0, (4, 3)), linewidth=1, zorder=1)
    axes.text(target, 1.01, f"target {percent(target)}", fontsize=8, color=INK_2, ha="center", va="bottom",
              transform=axes.get_xaxis_transform())
    axes.set_yticks(range(len(judges)), [JUDGES[judge][0] for judge in judges])
    axes.invert_yaxis()
    axes.set_xlim(0, 1.25)
    axes.set_xticks([0, 0.25, 0.5, 0.75, 1], ["0%", "25%", "50%", "75%", "100%"])
    axes.tick_params(axis="y", length=0)
    axes.grid(axis="x", color=RULE, linewidth=0.6, zorder=0)
    axes.set_title(title, loc="left", fontsize=11, fontweight="bold", pad=16)
    return figureBytes(figure)


"""
* @brief Checks by kinds of broken rewrite: the share each check caught, darker for more.
"""
def mistakeHeatmap(statsByJudge: dict, mutations: list[str]) -> bytes:
    judges = list(statsByJudge)
    def caughtShare(judge: str, kind: str) -> float:
        hits, total = statsByJudge[judge]["byMutation"].get(kind, (0, 0))
        return hits / total if total else float("nan")
    values = [[caughtShare(judge, kind) for kind in mutations] for judge in judges]
    figure, axes = plt.subplots(figsize=(7.2, 0.45 * len(judges) + 1.6))
    colormap = LinearSegmentedColormap.from_list("blues", BLUE_RAMP)
    colormap.set_bad("#f0efec")
    axes.imshow(values, cmap=colormap, vmin=0, vmax=1, aspect="auto")
    for row, judge in enumerate(judges):
        for column, kind in enumerate(mutations):
            hits, total = statsByJudge[judge]["byMutation"].get(kind, (0, 0))
            label = f"{hits / total * 100:.0f}%" if total else "–"
            dark = total and hits / total >= 0.55
            axes.text(column, row, label, ha="center", va="center", fontsize=9,
                      color="white" if dark else INK, fontweight="bold" if dark else "normal")
    counts = {kind: max(statsByJudge[judge]["byMutation"].get(kind, (0, 0))[1] for judge in judges)
              for kind in mutations}
    axes.set_xticks(range(len(mutations)),
                    [f"{wrap(MISTAKES_SHORT.get(kind, kind), 12)}\n(n={counts[kind]})" for kind in mutations],
                    fontsize=8)
    axes.set_yticks(range(len(judges)), [JUDGES[judge][0] for judge in judges])
    axes.xaxis.tick_top()
    axes.tick_params(length=0)
    for spine in axes.spines.values():
        spine.set_visible(False)
    axes.set_xticks([x - 0.5 for x in range(1, len(mutations))], minor=True)
    axes.set_yticks([y - 0.5 for y in range(1, len(judges))], minor=True)
    axes.grid(which="minor", color="white", linewidth=2)
    axes.tick_params(which="minor", length=0)
    return figureBytes(figure)


"""
* @brief The embedding judge's two scores for good and broken rewrites, with the thresholds in use and the best ones.
* @post Two series per panel, so a legend; the thresholds are labeled lines.
"""
def embedChart(pairs: list[dict], best: dict | None) -> bytes:
    scored = [pair for pair in pairs if pair.get("embed") and "error" not in pair["embed"]]
    figure, panels = plt.subplots(1, 2, figsize=(7.2, 2.6), sharey=False)
    for axes, score, current, title in ((panels[0], "similarity", SIMILARITY_THRESHOLD, "Whole-prompt similarity"),
                                        (panels[1], "coverage", COVERAGE_THRESHOLD, "Worst-matched sentence")):
        bins = [0.2 + step * 0.025 for step in range(33)]
        for label, color, name in (("good", BLUE, "Good rewrites"), ("bad", ORANGE, "Broken rewrites")):
            axes.hist([pair["embed"][score] for pair in scored if pair["label"] == label], bins=bins,
                      histtype="step", linewidth=2, color=color, label=name)
        #Threshold labels sit above the plot, staggered, so they never cover a bar or each other
        above = axes.get_xaxis_transform()
        axes.axvline(current, color=INK_2, linestyle=(0, (4, 3)), linewidth=1)
        axes.text(current, 1.01, f"in use {current}", fontsize=7.5, color=INK_2, ha="center", transform=above)
        #A best threshold of 0 means the score is better ignored: no line, said in the title instead
        if best and best[score] > 0:
            axes.axvline(best[score], color=INK, linestyle=":", linewidth=1.2)
            axes.text(best[score], 1.09, f"best {best[score]}", fontsize=7.5, color=INK, ha="center", transform=above)
        elif best:
            title += " (best: don't use)"
        axes.set_title(title, loc="left", fontsize=9.5, fontweight="bold", pad=24)
        axes.set_xlabel("score (1 = same meaning)")
        axes.grid(axis="y", color=RULE, linewidth=0.6)
        axes.spines["left"].set_visible(True)
    panels[0].set_ylabel("rewrites")
    handles, labels = panels[0].get_legend_handles_labels()
    figure.tight_layout(rect=(0, 0.08, 1, 1))
    figure.legend(handles, labels, frameon=False, fontsize=8, loc="lower center", ncol=2)
    return figureBytes(figure)


def wrap(text: str, width: int) -> str:
    lines, line = [], ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return "\n".join(lines + [line])


#pdf creation
def registerFonts():
    for name, file in ((FONT, "DejaVuSans.ttf"), (BOLD, "DejaVuSans-Bold.ttf"), (MONO, "DejaVuSansMono.ttf")):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / file)))
    pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=BOLD, italic=FONT, boldItalic=BOLD)


#Characters the font can't draw (Japanese, most emoji) become "?" instead of black boxes
def safe(text: str, limit: int | None = None) -> str:
    glyphs = pdfmetrics.getFont(FONT).face.charToGlyph
    text = "".join(char if char in "\n\t" or ord(char) in glyphs else "?" for char in text)
    if limit and len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return escape(text).replace("\n", "<br/>")


def makeStyles() -> dict:
    base = ParagraphStyle("body", fontName=FONT, fontSize=9.5, leading=13.5, textColor=colors.HexColor(INK),
                          alignment=TA_LEFT)
    return {
        "title": ParagraphStyle("title", parent=base, fontName=BOLD, fontSize=20, leading=25, spaceAfter=4),
        "subtitle": ParagraphStyle("subtitle", parent=base, textColor=colors.HexColor(INK_2), spaceAfter=14),
        "h1": ParagraphStyle("h1", parent=base, fontName=BOLD, fontSize=14, leading=18, spaceBefore=6, spaceAfter=6),
        "h2": ParagraphStyle("h2", parent=base, fontName=BOLD, fontSize=11, leading=15, spaceBefore=8, spaceAfter=4),
        "body": ParagraphStyle("bodySpaced", parent=base, spaceAfter=6),
        "cell": ParagraphStyle("cell", parent=base, fontSize=8.5, leading=11.5),
        "cellBold": ParagraphStyle("cellBold", parent=base, fontName=BOLD, fontSize=8.5, leading=11.5),
        "small": ParagraphStyle("small", parent=base, fontSize=8, leading=11, textColor=colors.HexColor(INK_2)),
        "mono": ParagraphStyle("mono", parent=base, fontName=MONO, fontSize=7.5, leading=10),
    }


def chartImage(png: bytes, width: float = PAGE_WIDTH) -> Image:
    pixelWidth, pixelHeight = ImageReader(BytesIO(png)).getSize()
    return Image(BytesIO(png), width=width, height=width * pixelHeight / pixelWidth)


def table(rows: list[list], widths: list[float], header: bool = True) -> Table:
    built = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    commands = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, colors.HexColor(RULE)),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    if header:
        commands += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f4f3f0")),
                     ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor(INK_2))]
    built.setStyle(TableStyle(commands))
    return built


def statusCell(meets: bool, styles: dict) -> Paragraph:
    color, label = (GOOD, "Meets target") if meets else (CRITICAL, "Below target")
    return Paragraph(f'<font color="{color}">●</font> {label}', styles["cell"])


def footer(label: str):
    def draw(canvas, document):
        canvas.saveState()
        canvas.setFont(FONT, 7.5)
        canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawString(0.75 * inch, 0.5 * inch, f"Meaning-check calibration · {label}")
        canvas.drawRightString(letter[0] - 0.75 * inch, 0.5 * inch, f"Page {document.page}")
        canvas.restoreState()
    return draw


def glanceSection(statsByJudge: dict, catchTarget: float, alarmTarget: float, styles: dict) -> list:
    story = [Paragraph("At a glance", styles["h1"])]
    rows = [[Paragraph(text, styles["cellBold"]) for text in
             ("Check", "Broken rewrites caught", "Good rewrites wrongly rejected", "Cost per 1,000", "Result")]]
    for judge, stats in statsByJudge.items():
        rows.append([
            Paragraph(f"<b>{JUDGES[judge][0]}</b>", styles["cell"]),
            Paragraph(f"{percent(share(stats['caught'], stats['bad']))} "
                      f"<font color='{INK_2}'>({stats['caught']} of {stats['bad']})</font>", styles["cell"]),
            Paragraph(f"{percent(share(stats['alarms'], stats['good']))} "
                      f"<font color='{INK_2}'>({stats['alarms']} of {stats['good']})</font>", styles["cell"]),
            Paragraph(money(stats["costPer1000"]), styles["cell"]),
            statusCell(meetsTarget(stats, catchTarget, alarmTarget), styles),
        ])
    story.append(table(rows, [1.35 * inch, 1.55 * inch, 1.65 * inch, 1.05 * inch, 1.4 * inch]))
    story.append(Spacer(1, 10))
    for judge, stats in statsByJudge.items():
        name, about = JUDGES[judge]
        story.append(Paragraph(f"<b>{name}.</b> {verdictSentence(stats, catchTarget)} "
                               f"<font color='{INK_2}'>{about}</font>", styles["body"]))
    return story


#One example as a table and the space after it; callers keep them together (nested KeepTogethers misplace pages)
def exampleBlock(pair: dict, judge: str, styles: dict) -> list:
    if pair["label"] == "bad":
        what = f"Miss: {MISTAKES.get(pair['mutation'], pair['mutation']).lower()}, and the check let it through"
    else:
        what = "False alarm: nothing was broken, but the check rejected it"
    rows = [
        [Paragraph("<b>What happened</b>", styles["cell"]), Paragraph(safe(what), styles["cell"])],
        [Paragraph("<b>Original</b>", styles["cell"]), Paragraph(safe(pair["prompt"], TEXT_LIMIT), styles["mono"])],
        [Paragraph("<b>Rewrite</b>", styles["cell"]), Paragraph(safe(pair["rewrite"], TEXT_LIMIT), styles["mono"])],
        [Paragraph(f"<b>{JUDGES[judge][0]} said</b>", styles["cell"]),
         Paragraph(safe(explain(pair, judge), TEXT_LIMIT), styles["cell"])],
    ]
    #header=True tints the "What happened" row, so each example starts visibly
    return [table(rows, [1.25 * inch, PAGE_WIDTH - 1.25 * inch]), Spacer(1, 8)]


def examplesSection(statsByJudge: dict, count: int, styles: dict) -> list:
    story = [PageBreak(), Paragraph("Where each check went wrong", styles["h1"]),
             Paragraph("Real rewrites from this run. A <b>miss</b> is a broken rewrite the check let through; a "
                       "<b>false alarm</b> is a good rewrite it rejected. The last row is the check's own reason.",
                       styles["body"])]
    for judge, stats in statsByJudge.items():
        missed, alarms = pickExamples(stats["missed"], count), pickExamples(stats["falseAlarms"], count)
        if not missed and not alarms:
            continue
        heading = Paragraph(f"{JUDGES[judge][0]}: {len(stats['missed'])} misses, "
                            f"{len(stats['falseAlarms'])} false alarms", styles["h2"])
        blocks = [exampleBlock(pair, judge, styles) for pair in missed + alarms]
        #The heading moves to the next page with its first example rather than ending a page alone
        story.append(KeepTogether([heading] + blocks[0]))
        story += [KeepTogether(block) for block in blocks[1:]]
    return story


def appendixSection(statsByJudge: dict, summary: dict, styles: dict) -> list:
    story = [PageBreak(), Paragraph("Appendix: full numbers", styles["h1"])]
    rows = [[Paragraph(text, styles["cellBold"]) for text in
             ("Check", "Caught", "Likely range", "Wrongly rejected", "Likely range", "Couldn't judge")]]
    for judge, stats in statsByJudge.items():
        def interval(bounds):
            return f"{percent(bounds[0])}–{percent(bounds[1])}" if bounds else "–"
        rows.append([Paragraph(JUDGES[judge][0], styles["cell"]),
                     Paragraph(f"{stats['caught']}/{stats['bad']} ({percent(share(stats['caught'], stats['bad']))})",
                               styles["cell"]),
                     Paragraph(interval(stats["catchCI"]), styles["cell"]),
                     Paragraph(f"{stats['alarms']}/{stats['good']} "
                               f"({percent(share(stats['alarms'], stats['good']))})", styles["cell"]),
                     Paragraph(interval(stats["alarmCI"]), styles["cell"]),
                     Paragraph(str(stats["errors"]), styles["cell"])])
    story.append(table(rows, [1.4 * inch, 1.1 * inch, 1.05 * inch, 1.35 * inch, 1.05 * inch, 1.05 * inch]))
    models = ", ".join(f"{key[:-5]}: {summary[key]}" for key in ("validatorModel", "judgeModel", "jevModel",
                                                                  "embedModel", "nliModel") if summary.get(key))
    if models:
        story.append(Paragraph(f"Models: {safe(models)}", styles["small"]))
    story.append(Paragraph("What the terms mean", styles["h2"]))
    for term, meaning in (
            ("Good rewrite", "The shortest version of a prompt that still asks for everything. A check should let it through."),
            ("Broken rewrite", "A good rewrite broken on purpose in one known way (the heatmap's columns). A check "
                               "should reject it."),
            ("Caught", "Share of broken rewrites the check rejected. Higher is better."),
            ("Wrongly rejected", "Share of good rewrites the check rejected (a false alarm). Lower is better: each one "
                                 "throws away a saving or costs a retry."),
            ("Likely range", "The 95% Wilson interval: with this many examples, the true rate is very likely inside "
                             "it. Narrower with more examples."),
            ("Couldn't judge", "Rewrites the check failed to answer (an API error). They're left out of its rates."),
            ("Cost per 1,000", "API spend for 1,000 checks at this run's prices. The pipeline gate only pays for the "
                               "Validator on rewrites the free checks don't settle.")):
        story.append(Paragraph(f"<b>{term}.</b> {meaning}", styles["body"]))
    return story


"""
* @brief Writes the PDF report for a run.
* @post The checks shown are those with at least one verdict in the run, in JUDGES order. The embedding section
*       appears only when the run has embedding verdicts. Returns the path written.
"""
def buildReport(summary: dict, pairs: list[dict], label: str, outPath: Path, catchTarget: float = 0.95,
                alarmTarget: float = 0.05, examples: int = 2) -> Path:
    registerFonts()
    styleCharts()
    styles = makeStyles()
    statsByJudge = {judge: stats for judge in JUDGES
                    if (stats := judgeStats(pairs, judge))["bad"] + stats["good"]}
    good = sum(pair["label"] == "good" for pair in pairs)
    mutations = [kind for kind in MISTAKES if any(pair["mutation"] == kind for pair in pairs)]

    story = [
        Paragraph("How well do our meaning checks work?", styles["title"]),
        Paragraph(f"Calibration run <b>{safe(label)}</b> · report made {date.today():%B %d, %Y}", styles["subtitle"]),
        Paragraph("Our optimizer shortens prompts. Each check below decides whether a shortened prompt still asks for "
                  "the same thing. To test the checks, we gave them rewrites whose right answer we already know: "
                  f"<b>{good} good rewrites</b> (shortest faithful versions) and <b>{len(pairs) - good} broken "
                  "rewrites</b> (a good rewrite broken on purpose in one known way). A useful check catches the "
                  f"broken ones and leaves the good ones alone. Our target: catch at least {percent(catchTarget)} "
                  f"and wrongly reject at most {percent(alarmTarget)}.", styles["body"]),
    ]
    story += glanceSection(statsByJudge, catchTarget, alarmTarget, styles)

    story += [PageBreak(), Paragraph("Catching broken rewrites vs. leaving good ones alone", styles["h1"]),
              Paragraph("Longer bars are better on the first chart and worse on the second. The thin line on each "
                        "bar is the likely range; the dashed line is the target.", styles["body"]),
              chartImage(rateChart(statsByJudge, "caught", "bad", "catchCI", "Broken rewrites caught", BLUE,
                                   catchTarget)),
              Spacer(1, 10),
              chartImage(rateChart(statsByJudge, "alarms", "good", "alarmCI", "Good rewrites wrongly rejected", ORANGE,
                                   alarmTarget))]
    if mutations:
        story += [PageBreak(), Paragraph("Which kinds of broken rewrite each check catches", styles["h1"]),
                  Paragraph("Each cell is the share of that kind of broken rewrite the check caught; darker means more. "
                            "n is how many of that kind the run had: a percentage from 3 examples is a rough guide only.",
                            styles["body"]),
                  chartImage(mistakeHeatmap(statsByJudge, mutations))]
    if "embed" in statsByJudge:
        best = summary.get("embedBestThresholds")
        text = (f"The embedding judge passes a rewrite when both scores reach their thresholds (in use: similarity "
                f"{SIMILARITY_THRESHOLD}, coverage {COVERAGE_THRESHOLD}). Where the blue and orange shapes overlap, "
                "no threshold can separate good from broken.")
        if best:
            text += (f" The best thresholds on this run (similarity {best['similarity']}, coverage {best['coverage']}) "
                     f"would catch {percent(best['catchRate'])} and wrongly reject {percent(best['falseAlarmRate'])}; "
                     "they were fitted on these same rewrites, so expect a little worse on new ones.")
        story += [Spacer(1, 14), Paragraph("The embedding judge's scores", styles["h2"]),
                  Paragraph(text, styles["body"]), chartImage(embedChart(pairs, best))]

    story += examplesSection(statsByJudge, examples, styles)
    story += appendixSection(statsByJudge, summary, styles)

    outPath.parent.mkdir(parents=True, exist_ok=True)
    document = SimpleDocTemplate(str(outPath), pagesize=letter, leftMargin=0.75 * inch, rightMargin=0.75 * inch,
                                 topMargin=0.75 * inch, bottomMargin=0.8 * inch,
                                 title=f"Meaning-check calibration: {label}", author="TokenWatching evals")
    document.build(story, onFirstPage=footer(label), onLaterPages=footer(label))
    return outPath


def main():
    parser = argparse.ArgumentParser(description="Write a PDF report for a calibration run.")
    parser.add_argument("label", help="the run's label (evals/results/LABEL.summary.json and LABEL.jsonl)")
    parser.add_argument("--out", type=Path, help="where to write the PDF (default: evals/results/LABEL.report.pdf)")
    parser.add_argument("--target-catch", type=float, default=0.95, help="share of broken rewrites a check should "
                                                                          "catch (default: 0.95)")
    parser.add_argument("--target-false-alarm", type=float, default=0.05,
                        help="most good rewrites a check may reject (default: 0.05)")
    parser.add_argument("--examples", type=int, default=2, help="misses and false alarms shown per check (default: 2)")
    args = parser.parse_args()
    summary, pairs = loadRun(args.label)
    outPath = buildReport(summary, pairs, args.label, args.out or RESULTS_DIR / f"{args.label}.report.pdf",
                          args.target_catch, args.target_false_alarm, args.examples)
    print(f"Report: {outPath.resolve().relative_to(REPO) if outPath.resolve().is_relative_to(REPO) else outPath}")


if __name__ == "__main__":
    main()
