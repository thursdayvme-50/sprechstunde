"""After-call recap: a short SMS with a link to a web page listing corrections and new words."""

from __future__ import annotations

import html
from typing import Any


def sms_text(recap: dict[str, Any], url: str) -> str:
    name = recap.get("name") or ""
    n_corr = len(recap.get("corrections", []))
    n_vocab = len(recap.get("vocabulary", []))
    greeting = f"Hallo {name}! " if name else "Hallo! "
    return (
        f"{greeting}Danke für deinen Anruf bei der Sprechstunde. "
        f"Today: {n_corr} correction(s), {n_vocab} new word(s). Your recap: {url} – Bis bald, Lena"
    )


def html_page(recap: dict[str, Any]) -> str:
    e = html.escape
    rows = "".join(
        f"<tr><td class='bad'>{e(c.get('said', ''))}</td><td class='good'>{e(c.get('correct', ''))}</td>"
        f"<td>{e(c.get('category', ''))}</td><td>{e(c.get('tip', ''))}</td></tr>"
        for c in recap.get("corrections", [])
    ) or "<tr><td colspan='4'>No corrections this time – sehr gut!</td></tr>"
    vocab = "".join(
        f"<li><b>{e(v.get('word', ''))}</b> – {e(v.get('meaning', ''))}</li>" for v in recap.get("vocabulary", [])
    ) or "<li>No new words saved.</li>"
    extra = ""
    if recap.get("praise"):
        extra += f"<p><b>Gut gemacht:</b> {e(recap['praise'])}</p>"
    if recap.get("practise"):
        extra += f"<p><b>Nächstes Mal üben:</b> {e(recap['practise'])}</p>"
    who = e(recap.get("name") or "Learner")
    level = e(recap.get("level") or "–")
    return f"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sprechstunde – Recap</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;padding:0 1rem;color:#1d1d1f;line-height:1.5}}
h1{{font-size:1.6rem;margin-bottom:.2rem}} .meta{{color:#666;margin-top:0}}
table{{border-collapse:collapse;width:100%;margin:1rem 0}} td,th{{border-bottom:1px solid #e5e5e5;padding:.5rem;text-align:left;vertical-align:top}}
.bad{{color:#b3261e;text-decoration:line-through}} .good{{color:#146c2e;font-weight:600}}
</style></head><body>
<h1>Deine Sprechstunde</h1>
<p class="meta">{who} · Level {level} · Call #{recap.get('call_number', 1)}</p>
{extra}
<h2>Corrections</h2>
<table><tr><th>You said</th><th>Better</th><th>Type</th><th>Tip</th></tr>{rows}</table>
<h2>New words</h2><ul>{vocab}</ul>
<p>Call again any time – Lena remembers what you practised.</p>
</body></html>"""
