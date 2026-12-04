"""Generate the <=3 page assignment PDF from actual submitted crawl/sample data."""
from __future__ import annotations

from collections import Counter
from html import escape
from pathlib import Path
import csv
import json


def make_pdf(sample_folder, export_folder, output_file, team, github, notes):
    """Produce 4 figures, numeric score and an editable approach narrative; never invent metrics."""
    import matplotlib.pyplot as plt
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, PageBreak, Table, TableStyle

    sample = Path(sample_folder)
    exports = Path(export_folder)
    score = json.loads((sample / "score.json").read_text(encoding="utf-8"))
    summary = json.loads((exports / "summary.json").read_text(encoding="utf-8"))
    domain_rows = list(csv.DictReader((exports / "domains.csv").open(encoding="utf-8")))
    checked = list(csv.DictReader((sample / "sample_results.csv").open(encoding="utf-8")))
    if score["audit_mode"] != "live":
        raise ValueError("Final PDF requires a live sample audit, not offline demo scoring")
    out = Path(output_file)
    out.parent.mkdir(parents=True, exist_ok=True)
    image_dir = out.parent / "figures"
    image_dir.mkdir(parents=True, exist_ok=True)

    def chart(number, title, labels, vals, xlabel, rotate=False):
        """Draw one readable PNG with the chart title and labels."""
        fig, ax = plt.subplots(figsize=(6.1, 2.45))
        ax.bar([str(x) for x in labels], vals, color="#37648a")
        ax.set_title(title, fontsize=11, loc="left", weight="semibold")
        ax.set_ylabel(xlabel)
        if rotate:
            ax.tick_params(axis="x", labelrotation=25)
        ax.spines[["right", "top"]].set_visible(False)
        fig.tight_layout()
        dest = image_dir / f"figure_{number}.png"
        fig.savefig(dest, dpi=145)
        plt.close(fig)
        return dest

    decisions = Counter(r["decision"] for r in domain_rows)
    fig1 = chart(1, "Homepages by outcome", list(decisions), list(decisions.values()), "Domains", True)
    tlds = Counter(r["domain"].rsplit(".", 1)[-1] for r in domain_rows if r["decision"] == "greek")
    tops = tlds.most_common(7)
    fig2 = chart(2, "Top TLDs among accepted domains", ["."+k for k,_ in tops],
                 [v for _,v in tops], "Domains")
    buckets = {"<50%":0, "50–69%":0, "70–89%":0, "90–100%":0, "Down/blank":0}
    for r in checked:
        val = r["checked_share"]
        if not val:
            buckets["Down/blank"] += 1
            continue
        x = float(val)
        key = "<50%" if x < .5 else "50–69%" if x < .7 else "70–89%" if x < .9 else "90–100%"
        buckets[key] += 1
    fig3 = chart(3, "Random-sample Greek-word shares", list(buckets), list(buckets.values()), "Sampled domains")
    top_sources = Counter(r["discovery_method"] or "unknown" for r in domain_rows if r["decision"] == "greek")
    common = top_sources.most_common(6)
    fig4 = chart(4, "Discovery methods of accepted domains", [str(k) for k,_ in common],
                 [v for _,v in common], "Accepted domains", True)

    styles = getSampleStyleSheet()
    # use a locally installed Unicode font for Greek team names if available.
    candidates = [Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                  Path("C:/Windows/Fonts/arial.ttf"),
                  Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf")]
    for font_path in candidates:
        if font_path.exists():
            pdfmetrics.registerFont(TTFont("GreekReportFont", str(font_path)))
            for name in ("Title", "BodyText", "Heading2"):
                styles[name].fontName = "GreekReportFont"
            break
    title_style, body = styles["Title"], styles["BodyText"]
    body.leading = 13
    doc = SimpleDocTemplate(str(out), pagesize=A4, rightMargin=20*mm, leftMargin=20*mm,
                            topMargin=16*mm, bottomMargin=16*mm)
    story = [Paragraph("Greek Website Crawl - Assignment 2, Part A", title_style),
             Spacer(1, 9),
             Paragraph("<b>Team:</b> " + escape(team), body),
             Paragraph("<b>GitHub:</b> " + escape(github), body),
             Spacer(1, 12)]
    numbers = [["N: accepted domains", str(score["N"])],
               ["n: random sample", str(score["n"])],
               ["k: passing sample", str(score["k"])],
               ["k/n: verified share", f"{score['k_over_n']:.3f}"],
               ["P: projected Greek domains", f"{score['P']:.1f}"],
               ["Official score", f"{score['Score']:,.1f}"]]
    tbl = Table(numbers, colWidths=[90*mm, 48*mm])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,-1), colors.whitesmoke),
        ("BOTTOMPADDING", (0,0), (-1,-1), 6),
        ("TOPPADDING", (0,0), (-1,-1), 6),
        ("LINEBELOW", (0,-1), (-1,-1), 1.4, colors.HexColor("#37648a")),
    ]))
    story.extend([tbl, Spacer(1, 10),
                  Paragraph(f"<b>Sampling seed:</b> {score['seed']} (uniform without replacement). "
                            "The check uses current homepage text and treats unavailable websites as failures.", body),
                  Spacer(1, 10), Image(str(fig1), width=160*mm, height=64*mm),
                  Paragraph("<b>Figure 1.</b> Homepage outcomes indicate how many discovered "
                            "domains were accepted, rejected, blank or unavailable.", body),
                  PageBreak(),
                  Image(str(fig2), width=160*mm, height=63*mm),
                  Paragraph("<b>Figure 2.</b> Accepted-domain distribution across top-level domains; "
                            "this is a discovery characteristic, not an acceptance criterion.", body),
                  Spacer(1, 6), Image(str(fig3), width=160*mm, height=63*mm),
                  Paragraph("<b>Figure 3.</b> Greek-word share among randomly audited homepages, "
                            "including sites that became unavailable.", body),
                  PageBreak(),
                  Image(str(fig4), width=160*mm, height=63*mm),
                  Paragraph("<b>Figure 4.</b> The crawling mechanisms responsible for accepted domains.", body),
                  Spacer(1, 12), Paragraph("Approach and reflections", styles["Heading2"])])
    source_text = Path(notes).read_text(encoding="utf-8")
    for paragraph in source_text.split("\n\n"):
        paragraph = " ".join(line for line in paragraph.splitlines() if not line.startswith("#"))
        if paragraph.strip():
            story.extend([Paragraph(escape(paragraph), body), Spacer(1, 8)])
    doc.build(story)
