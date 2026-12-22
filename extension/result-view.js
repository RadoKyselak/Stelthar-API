/*
 * Mirador: the result card.
 *
 * One renderer for both surfaces, the in-page card and the toolbar popup. It
 * draws the API's `display` block (a claim check) or a lookup result (one
 * official figure).
 *
 * Visual language: plain and modern. System type, one accent color, soft
 * borders, a small tinted status badge, no gradients, glass or animation.
 * Nothing suggests an official government product (no banner, seal or
 * flag): this is an independent tool that cites government data.
 *
 * Safety: results contain text from claims and web pages, so every string
 * goes in through textContent and only http(s) links are clickable.
 */
(function (global) {
  "use strict";

  const CSS = `
.mv { --ink:#111827; --ink2:#374151; --muted:#6b7280; --line:#e5e7eb; --subtle:#f9fafb; --bg:#ffffff;
  --accent:#2563eb; --accent-hover:#1d4ed8; --on-accent:#ffffff; --focus:#2563eb;
  --tone:#4b5563; --tint:#f3f4f6;
  font: 14px/1.5 ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  color: var(--ink); text-align: left; -webkit-font-smoothing: antialiased; }
.mv *, .mv *::before, .mv *::after { box-sizing: border-box; }
.mv [data-verdict="supported"] { --tone:#15803d; --tint:#ecfdf3; }
.mv [data-verdict="mostly-accurate"] { --tone:#a16207; --tint:#fef9e7; }
.mv [data-verdict="misleading"] { --tone:#c2410c; --tint:#fff4ed; }
.mv [data-verdict="contradicted"] { --tone:#b91c1c; --tint:#fef2f2; }
.mv [data-verdict="unavailable"] { --tone:#0369a1; --tint:#f0f9ff; }
.mv a, .mv button { font-family: inherit; }
.mv a:focus-visible, .mv button:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; border-radius: 6px; }

.mv-alert { }
.mv-alert-h { display: inline-flex; align-items: center; gap: 7px; margin: 0; padding: 3px 10px 3px 8px;
  border-radius: 6px; background: var(--tint); color: var(--tone); font-size: 13px; font-weight: 600; line-height: 1.4; }
.mv-alert-h::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex: none; }
.mv-alert-b { margin: 8px 0 0; font-size: 14px; color: var(--ink2); }

.mv-sec { margin-top: 14px; }
.mv-label { font-size: 12px; font-weight: 500; color: var(--muted); }
.mv-fig { margin: 1px 0 0; font-size: 30px; font-weight: 650; letter-spacing: -0.02em; line-height: 1.15;
  font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.mv-fig.mv-long { font-size: 20px; letter-spacing: -0.01em; }
.mv-what { margin: 3px 0 0; font-size: 13px; color: var(--muted); }
.mv-note { margin: 10px 0 0; font-size: 12.5px; color: var(--muted); }

.mv-table { width: 100%; border-collapse: collapse; font-size: 14px; font-variant-numeric: tabular-nums; }
.mv-table th { text-align: left; font-size: 12px; font-weight: 500; color: var(--muted); padding: 0 8px 4px 0; }
.mv-table td { text-align: left; padding: 6px 8px 6px 0; border-top: 1px solid var(--line); }
.mv-table td:nth-child(2) { font-weight: 650; }

.mv-foot { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }
.mv-src { margin: 0 0 10px; font-size: 12.5px; color: var(--muted); overflow-wrap: anywhere; }
.mv a { color: var(--accent); text-decoration: none; }
.mv a:hover { text-decoration: underline; }
.mv-actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.mv-btn { appearance: none; border: 0; border-radius: 8px; cursor: pointer; padding: 7px 12px;
  font-size: 13px; font-weight: 600; line-height: 1.2; background: var(--accent); color: var(--on-accent); }
.mv-btn:hover { background: var(--accent-hover); }
.mv-btn-outline { background: transparent; color: var(--ink); box-shadow: inset 0 0 0 1px var(--line); }
.mv-btn-outline:hover { background: var(--subtle); }
.mv-linkbtn { appearance: none; border: 0; background: none; padding: 0; cursor: pointer; font-size: 13px;
  font-weight: 500; color: var(--muted); }
.mv-linkbtn:hover { color: var(--ink); }
.mv-status { font-size: 12.5px; color: var(--muted); }
.mv-how { margin: 8px 0 0; font-size: 12px; color: var(--muted); }
.mv-loading { margin: 0; font-size: 13px; color: var(--muted); }
.mv-fc { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }
.mv-fc-list { list-style: none; margin: 6px 0 0; padding: 0; }
.mv-fc-list li { margin-top: 8px; font-size: 13.5px; line-height: 1.4; overflow-wrap: anywhere; }
.mv-fc-meta { display: block; margin-top: 2px; font-size: 12.5px; color: var(--muted); }

.mv { --mark:#fef3c7; --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.mv-ex { margin: 12px 0 0; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
.mv-ex-h { margin: 0; padding: 6px 10px; font-size: 11.5px; color: var(--muted); background: var(--subtle);
  border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
.mv-ex-t { width: 100%; border-collapse: collapse; font: 12px/1.4 var(--mono); font-variant-numeric: tabular-nums; }
.mv-ex-t td { padding: 5px 10px; border-top: 1px solid var(--line); color: var(--ink2); vertical-align: top; }
.mv-ex-t tr:first-child td { border-top: 0; }
.mv-ex-t td:last-child { text-align: right; white-space: nowrap; }
.mv-ex-t tr.mv-cited td { background: var(--mark); color: var(--ink); font-weight: 700; }
.mv-ex-n { margin: 0; padding: 6px 10px; font-size: 11.5px; color: var(--muted); border-top: 1px solid var(--line); }
.mv-quote { margin: 12px 0 0; padding: 2px 0 2px 10px; border-left: 3px solid var(--line); font-size: 13px; color: var(--ink2); }
.mv-quote-by { display: block; margin-top: 3px; font-size: 11.5px; color: var(--muted); }

/* How the claim was read: the measure, place and period the answer is for. */
.mv-read { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 0; padding: 0; list-style: none; }
.mv-read li { padding: 2px 8px; border: 1px solid var(--line); border-radius: 999px; font-size: 12px; color: var(--ink2);
  overflow-wrap: anywhere; }
.mv-read b { font-weight: 500; color: var(--muted); }
.mv-rev { margin: 10px 0 0; padding: 8px 10px; border-left: 3px solid var(--tone); background: var(--subtle);
  font-size: 13px; color: var(--ink2); }
.mv-meta { margin: 0 0 10px; font-size: 12.5px; color: var(--muted); }

/* A passage: how its claims fell, then each claim, opened on request. */
.mv-tally-h { margin: 0; font-size: 15px; font-weight: 600; color: var(--ink); }
.mv-page { margin: 4px 0 0; font-size: 13px; color: var(--muted); overflow-wrap: anywhere; }
.mv-tally-l { display: flex; flex-wrap: wrap; gap: 6px 14px; margin: 6px 0 0; padding: 0; list-style: none; }
.mv-tally-l li { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: var(--tone); }
.mv-tally-l li::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.mv-claims { margin: 14px 0 0; padding: 0; list-style: none; border-top: 1px solid var(--line); }
.mv-claims > li { border-bottom: 1px solid var(--line); }
.mv-claims summary { display: grid; grid-template-columns: auto 1fr; gap: 2px 10px; padding: 10px 0; cursor: pointer;
  list-style: none; }
.mv-claims summary::-webkit-details-marker { display: none; }
.mv-claims summary:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; border-radius: 6px; }
.mv-claim-v { grid-row: 1 / span 2; align-self: start; display: inline-flex; align-items: center; gap: 6px; min-width: 104px;
  margin-top: 1px; line-height: 1.35; font-size: 12.5px; font-weight: 600; color: var(--tone); }
.mv-claim-v::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex: none;
  align-self: flex-start; margin-top: 5px; }
.mv-claim-t { font-size: 14px; color: var(--ink); overflow-wrap: anywhere; }
.mv-claim-s { grid-column: 2; font-size: 12.5px; color: var(--muted); overflow-wrap: anywhere; }
.mv-claim-b { padding: 4px 0 16px; }
.mv-claim-b > .mv-note:first-child { margin-top: 0; }
.mv-claims .mv-fig { font-size: 24px; }

/* Charts: drawn from the answer's own numbers; every one has the same facts in words. */
.mv-chart { margin-top: 14px; padding: 12px 12px 10px; border: 1px solid var(--line); border-radius: 12px; background: var(--bg); }
.mv-chart .mv-label { margin-bottom: 6px; }
.mv-svg { display: block; width: 100%; height: auto; overflow: visible; }
.mv-ax { font: 500 10.5px ui-sans-serif, -apple-system, "Segoe UI", sans-serif; fill: #6b6b6b; }
.mv-lab { font: 600 12px ui-sans-serif, -apple-system, "Segoe UI", sans-serif; fill: #0b0b0b; }
.mv-lab.mv-b { font-weight: 700; }
.mv-axis-line { stroke: #0b0b0b; stroke-width: 2; }
.mv-tick { stroke: #0b0b0b; stroke-width: 1.5; }
.mv-dash { stroke: #0b0b0b; stroke-width: 2; stroke-dasharray: 5 4; }
.mv-grid { stroke: var(--line); stroke-width: 1; }
.mv-band-claim { fill: #cdeed6; }
.mv-band-match { fill: #fde3a7; }
.mv-dot-official { fill: #0b0b0b; }
.mv-dot-claim { fill: #fff; stroke: #0b0b0b; stroke-width: 2.4; }
.mv-dot-wrong { fill: #b91c1c; }
.mv-dot-mark { fill: #ffe58a; stroke: #0b0b0b; stroke-width: 2; }
.mv-gap { fill: none; stroke: #b91c1c; stroke-width: 2; }
.mv-gap-t { fill: #b91c1c; }
.mv-line { fill: none; stroke: #0b0b0b; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.mv-line-2 { stroke: #d81e28; }
.mv-line-before { stroke: #b9b9b4; stroke-width: 1.7; }
.mv-line-heavy { stroke-width: 3.2; }
.mv-spark .mv-line { stroke-width: 3; }
.mv-shade { fill: #ffe58a; opacity: .55; }
.mv-sides { display: flex; justify-content: space-between; margin-top: 2px; font-size: 12.5px; font-weight: 600; color: var(--ink2); }
.mv-seat { margin: 8px 0 0; font-size: 13px; color: var(--ink); min-height: 1.5em; }
.mv-key { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-top: 8px; font-size: 12px; color: var(--ink2); }
.mv-key i { display: inline-block; width: 10px; height: 10px; margin-right: 5px; border-radius: 50%; border: 2px solid; vertical-align: -1px; }
.mv-chart-key { margin: 8px 0 0; font-size: 12px; line-height: 1.45; color: var(--muted); }
.mv-delta { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 10px; margin-top: 6px; }
.mv-delta b { font-size: 22px; line-height: 1.1; letter-spacing: -.02em; }
.mv-delta span { font-size: 12.5px; color: var(--muted); }
.mv-snap { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; border: 0; padding: 0; }
.mv-snap-t { padding: 10px; border-radius: 10px; background: var(--subtle); min-width: 0; }
.mv-snap-t span { display: block; font-size: 12px; color: var(--ink2); }
.mv-snap-t b { display: block; font-size: 24px; line-height: 1.2; letter-spacing: -.03em; }
.mv-snap-t em { display: block; font-style: normal; font-size: 11px; color: var(--muted); }
.mv-spark { display: block; width: 100%; height: 30px; margin-top: 6px; }
.mv-steps { list-style: none; margin: 6px 0 2px; padding: 0; }
.mv-step { position: relative; padding: 0 0 14px 28px; }
.mv-step::before { content: ""; position: absolute; left: 4px; top: 3px; width: 12px; height: 12px; border-radius: 50%;
  background: var(--bg); border: 3px solid #0b0b0b; }
.mv-step.mv-on::before { background: #0b0b0b; }
.mv-step.mv-last.mv-on::before { background: #ffe58a; }
.mv-step::after { content: ""; position: absolute; left: 12px; top: 21px; bottom: -3px; width: 2px; background: #0b0b0b; }
.mv-step.mv-last { padding-bottom: 0; }
.mv-step.mv-last::after { display: none; }
.mv-step b { display: block; font-size: 14px; line-height: 1.3; }
.mv-step span { font-size: 12.5px; color: var(--muted); }
.mv-labelcard { padding: 0; overflow: hidden; border: 2px solid #0b0b0b; }
.mv-lh { padding: 10px 12px; background: #0b0b0b; color: #fff; }
.mv-lh b { display: block; font-size: 17px; }
.mv-lh span { font-size: 12px; color: #b9b9b4; }
.mv-labelcard p { margin: 0; padding: 10px 12px; border-top: 1px solid var(--line); }
.mv-labelcard p i { display: block; font-style: normal; font-size: 12px; font-weight: 700; }
.mv-labelcard p span { display: block; font-size: 13.5px; margin-top: 2px; }
.mv-on-label i::before { content: "✓  "; color: #15803d; }
.mv-off-label { background: #fdf1f0; }
.mv-off-label i::before { content: "✕  "; color: #b91c1c; }
.mv-paper { padding: 16px 18px; border: 1px solid #cfcfc9; border-radius: 2px; box-shadow: 0 8px 22px rgba(0,0,0,.09); }
.mv-kicker { display: block; font-size: 10.5px; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
.mv-paper b { display: block; margin: 8px 0 6px; font: 700 18px Georgia, "Times New Roman", serif; }
.mv-paper p { margin: 0 0 8px; font: 500 15px/1.4 Georgia, "Times New Roman", serif; }
.mv-paper mark { background: #ffe58a; color: #0b0b0b; padding: 1px 3px; }
.mv-paper em { font: italic 13px Georgia, "Times New Roman", serif; color: var(--ink2); }
.mv-rule { height: 6px; margin-top: 9px; border-radius: 3px; background: #ececE7; }
.mv-nf { border: 3px solid #0b0b0b; border-radius: 0; padding: 10px 12px; }
.mv-nf h4 { margin: 0; font: 800 26px/1 "Helvetica Neue", Arial, sans-serif; letter-spacing: -.02em; }
.mv-nf p { margin: 4px 0 6px; font-size: 12px; }
.mv-nf-bar { height: 9px; background: #0b0b0b; }
.mv-nf-bar.mv-thin { height: 4px; margin-bottom: 10px; }
.mv-nf-cal { display: flex; justify-content: space-between; align-items: baseline; font: 800 19px "Helvetica Neue", Arial, sans-serif; }
.mv-nf-cal b { font-size: 38px; line-height: 1.15; }
.mv-cmp { display: grid; grid-template-columns: 44px 1fr auto; gap: 8px; align-items: center; margin-top: 6px; font-size: 12.5px; font-weight: 700; }
.mv-track { display: block; }
.mv-cbar { display: block; height: 14px; border-radius: 3px; background: #0b0b0b; min-width: 3px; }
.mv-cbar.mv-claimbar { background: transparent; box-shadow: inset 0 0 0 2px #b91c1c; }
.mv-cmp em { font-style: normal; text-align: right; }
.mv-choices { display: flex; flex-direction: column; gap: 6px; margin-top: 12px; }
.mv-choice { text-align: left; padding: 9px 12px; border: 1px solid var(--line); border-radius: 10px; background: var(--bg);
  color: var(--ink); font-size: 13.5px; line-height: 1.4; cursor: pointer; }
.mv-choice:hover { border-color: var(--ink); background: var(--subtle); }
.mv-choice-t { margin: 0; font-size: 13.5px; color: var(--ink2); }
.mv-next { flex-direction: row; flex-wrap: wrap; margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--line); }
.mv-next .mv-label { flex-basis: 100%; }
.mv-next .mv-choice { border: 1.5px solid #0b0b0b; border-radius: 999px; padding: 6px 12px; font-size: 13px; font-weight: 600; }
.mv-st { font: 700 14px ui-sans-serif, -apple-system, "Segoe UI", sans-serif; pointer-events: none; }
.mv-cell { cursor: pointer; }
.mv-scale { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; margin-top: 6px; font-size: 12px; color: var(--ink2); }
.mv-scale i { flex: 0 0 96px; height: 8px; border-radius: 4px; background: linear-gradient(90deg, rgba(11,11,11,.08), rgba(11,11,11,.9)); }
.mv-scale em { font-style: normal; color: var(--muted); }
@keyframes mv-seat-in { from { opacity: 0; } }
.mv-fill circle { animation: mv-seat-in 1ms steps(1, end) backwards; }
@media (prefers-reduced-motion: reduce) { .mv-fill circle { animation: none; } }
.mv-pass { margin: 10px 0 0; font-size: 15px; line-height: 1.8; color: var(--ink); overflow-wrap: anywhere; white-space: pre-wrap; }
.mv-pass u { text-decoration: none; padding: 1px 2px; border-bottom: 3px solid var(--tone); border-radius: 3px;
  background: var(--tint); cursor: pointer; }
.mv-pass u:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
.mv-bar { display: flex; height: 8px; gap: 2px; margin-top: 10px; border-radius: 4px; overflow: hidden; }
.mv-bar i { background: var(--tone); }
.mv-pick { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.mv-pick select { flex: 1 1 150px; min-width: 0; padding: 8px 10px; border: 1px solid var(--line); border-radius: 10px;
  background: var(--bg); color: var(--ink); font: inherit; font-size: 13.5px; }
.mv-pick select:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
.mv-btn:disabled { opacity: .5; cursor: default; }
.mv-mine .mv-linkbtn { margin-left: 8px; font-size: 12.5px; text-decoration: underline; }
`;

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null && text !== "") e.textContent = String(text);
    return e;
  }

  function safeUrl(u) {
    try {
      const url = new URL(String(u || ""));
      return url.protocol === "https:" || url.protocol === "http:" ? url.href : "";
    } catch (e) {
      return "";
    }
  }

  function link(href, text, title) {
    const url = safeUrl(href);
    const a = el(url ? "a" : "span", "", text);
    if (url) {
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
    }
    if (title) a.title = title;
    return a;
  }

  /** Copy plain text, plus HTML (with a live link) where the browser allows. */
  async function copyText(plain, html) {
    try {
      if (html && global.ClipboardItem) {
        await navigator.clipboard.write([new ClipboardItem({
          "text/plain": new Blob([plain], { type: "text/plain" }),
          "text/html": new Blob([html], { type: "text/html" }),
        })]);
        return true;
      }
      await navigator.clipboard.writeText(plain);
      return true;
    } catch (e) {
      try {
        const t = document.createElement("textarea");
        t.value = plain;
        t.setAttribute("readonly", "");
        t.style.cssText = "position:fixed;top:0;left:0;opacity:0;";
        document.body.appendChild(t);
        t.select();
        const ok = document.execCommand("copy");
        t.remove();
        return ok;
      } catch (e2) {
        return false;
      }
    }
  }

  function citeButton(plain, html) {
    const wrap = el("div", "mv-actions");
    const b = el("button", "mv-btn", "Copy citation");
    b.type = "button";
    const status = el("span", "mv-status");
    status.setAttribute("role", "status");
    b.addEventListener("click", async () => {
      const ok = await copyText(plain, html);
      status.textContent = ok ? "Citation copied." : "Couldn't copy. Select the text instead.";
      setTimeout(() => { status.textContent = ""; }, 2500);
    });
    wrap.append(b, status);
    return wrap;
  }

  /** "Copy link": the claim's own page, with what the check found. */
  function shareButton(d) {
    const url = safeUrl(d.share_url);
    if (!url) return null;
    const b = el("button", "mv-linkbtn", "Copy link");
    b.type = "button";
    b.title = "A link to this check, to send to someone";
    b.addEventListener("click", async () => {
      const text = [d.share_text, url].filter(Boolean).join("\n");
      const ok = await copyText(text);
      b.textContent = ok ? "Link copied" : "Couldn't copy";
      setTimeout(() => { b.textContent = "Copy link"; }, 2500);
    });
    return b;
  }

  /** The measure, place and period the answer is for, as labelled chips. */
  function readingChips(d) {
    const chips = (d.reading || []).filter((c) => c && c.value);
    if (!chips.length) return null;
    const ul = el("ul", "mv-read");
    ul.setAttribute("aria-label", "How the claim was read");
    chips.forEach((c) => {
      const li = el("li");
      li.append(el("b", "", `${c.label} `), document.createTextNode(c.value));
      ul.appendChild(li);
    });
    return ul;
  }

  function alertBox(key, heading, body) {
    const a = el("div", "mv-alert");
    a.dataset.verdict = key;
    a.appendChild(el("p", "mv-alert-h", heading));
    (Array.isArray(body) ? body : [body]).filter(Boolean)
      .forEach((t) => a.appendChild(el("p", "mv-alert-b", t)));
    return a;
  }

  // One plain-language sentence relating the claim to the official figure.
  function relationText(c) {
    if (!c.claim) return "";
    switch (c.relation) {
      case "exact": return "The claim matches the official figure.";
      case "first": return `The claim says ${c.claim}, the figure the agency first published.`;
      case "within": return `The claim says ${c.claim}, within the margin of the official figure.`;
      case "off": return `The claim says ${c.claim}, a difference of ${c.gap || c.gap_short}.`;
      default: return `The claim says ${c.claim}.`;
    }
  }

  function describe(c) {
    const when = [c.period, c.basis].filter(Boolean).join(", ");
    return [c.measure, c.place, when].filter(Boolean).join(", ");
  }

  function sourceLine(d) {
    const p = el("p", "mv-src");
    const sources = (d.sources || []).filter((s) => s && safeUrl(s.url));
    const data = sources.filter((s) => s.kind === "data");
    const web = sources.filter((s) => s.kind !== "data");
    if (data.length) {
      p.appendChild(document.createTextNode("Source: "));
      const seen = new Set();
      data.forEach((s) => {
        if (seen.has(s.url)) return;
        if (seen.size) p.appendChild(document.createTextNode("; "));
        seen.add(s.url);
        const detail = [s.dataset, s.identifier].filter(Boolean).join(", ");
        p.appendChild(link(s.url, s.agency, detail));
        if (detail) p.appendChild(document.createTextNode(`, ${detail}`));
      });
    } else if (web.length) {
      p.appendChild(document.createTextNode("Sources found by web search: "));
      const byDomain = new Map();
      web.forEach((s) => { if (!byDomain.has(s.domain)) byDomain.set(s.domain, s); });
      Array.from(byDomain.values()).slice(0, 3).forEach((s, i) => {
        if (i) p.appendChild(document.createTextNode(", "));
        p.appendChild(link(s.url, s.domain, s.title));
      });
    }
    return p.childNodes.length ? p : null;
  }

  // Older API responses carry no `display`; build the minimum from v1 fields.
  /** The published rows a figure was read from, the cited one marked. */
  function excerptBox(ex) {
    if (!ex || !Array.isArray(ex.rows) || !ex.rows.length) return null;
    const box = el("figure", "mv-ex");
    const head = [ex.heading, ex.units].filter(Boolean).join(" · ");
    if (head) box.appendChild(el("figcaption", "mv-ex-h", head));
    const table = el("table", "mv-ex-t");
    ex.rows.forEach((r) => {
      const tr = el("tr", r.cited ? "mv-cited" : "");
      if (r.cited) tr.setAttribute("aria-label", `Cited: ${r.label}, ${r.value}`);
      tr.append(el("td", "", r.label), el("td", "", r.value));
      table.appendChild(tr);
    });
    box.appendChild(table);
    if (ex.note) box.appendChild(el("p", "mv-ex-n", ex.note));
    return box;
  }

  /** For a web-search answer: the sentence on the official page it rests on. */
  function quoteBox(d) {
    const s = (d.sources || []).find((x) => x && x.kind === "web" && x.quote && safeUrl(x.url)
      && x.official) || (d.sources || []).find((x) => x && x.kind === "web" && x.quote && safeUrl(x.url));
    if (!s) return null;
    const q = el("blockquote", "mv-quote", `“${s.quote}”`);
    const by = el("span", "mv-quote-by");
    by.appendChild(link(s.url, s.domain || s.title));
    q.appendChild(by);
    return q;
  }

  const FC_MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function shortDate(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
    return m && +m[2] >= 1 && +m[2] <= 12 ? `${FC_MON[+m[2] - 1]} ${+m[3]}, ${m[1]}` : "";
  }

  /** Other outlets' published fact-checks of similar claims: shown, never used. */
  function factChecks(d) {
    const list = (d.fact_checks || [])
      .filter((f) => f && f.publisher && f.rating && safeUrl(f.url)).slice(0, 3);
    if (!list.length) return null;
    const sec = el("div", "mv-fc");
    sec.setAttribute("aria-label", "Other fact-checkers");
    sec.appendChild(el("div", "mv-label", "Other fact-checkers on similar claims"));
    const ul = el("ul", "mv-fc-list");
    list.forEach((f) => {
      const li = el("li");
      li.appendChild(link(f.url, f.title || f.claim || f.publisher));
      li.appendChild(el("span", "mv-fc-meta",
        [`${f.publisher}: \u201c${f.rating}\u201d`, shortDate(f.date)].filter(Boolean).join(" \u00b7 ")));
      ul.appendChild(li);
    });
    sec.append(ul, el("p", "mv-how",
      "Their ratings, found with Google's fact-check search. Not part of this check."));
    return sec;
  }

  // ---------------------------------------------------------------- charts
  // Drawn from numbers the API sends (backend/services/charts.py). Every chart
  // carries the same facts in words; a shape this file does not know is skipped.

  const SVG_NS = "http://www.w3.org/2000/svg";
  function svgEl(tag, attrs, text) {
    const e = document.createElementNS(SVG_NS, tag);
    Object.keys(attrs || {}).forEach((k) => e.setAttribute(k, String(attrs[k])));
    if (text !== undefined) e.textContent = String(text);
    return e;
  }
  // A seat's colour says who (party). Its fill says how they voted: filled for,
  // outlined against, grey for not voting. Colour never marks an answer good or bad.
  const PARTY_COLOR = { D: "#0015bc", R: "#d81e28", I: "#7a4fbf" };
  const PARTY_NAME = { D: "Democrats", R: "Republicans", I: "Independents" };
  const ABSTAIN = "#b4b4ae";
  const VOTE_WORD = { y: "voted for", n: "voted against", o: "did not vote" };
  const MONTHS_LONG = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December"];
  function monthLabel(ym, short) {
    const m = /^(\d{4})-(\d{2})$/.exec(String(ym || ""));
    if (!m) return String(ym || "");
    const name = MONTHS_LONG[Number(m[2]) - 1] || "";
    return `${short ? name.slice(0, 3) : name} ${m[1]}`.trim();
  }
  function unitValue(v, unit) {
    if (unit === "%") return `${v.toFixed(1)}%`;
    const a = Math.abs(v);
    const pre = unit === "$" ? "$" : "";
    if (a >= 1e12) return `${pre}${(v / 1e12).toFixed(2)}T`;
    if (a >= 1e9) return `${pre}${(v / 1e9).toFixed(1)}B`;
    if (a >= 1e6) return `${pre}${(v / 1e6).toFixed(1)}M`;
    if (a >= 1e4) return `${pre}${Math.round(v).toLocaleString("en-US")}`;
    return unit === "$" ? `$${v.toFixed(2)}` : String(Math.round(v * 100) / 100);
  }

  const DRAWN = new Set(); // roll calls already drawn once on this page

  /** Where each seat of a chamber sits: arcs filled left to right. */
  function seatLayout(total, cx, cy, small) {
    const rows = small ? 5 : 11;
    const r0 = small ? 96 : 84, r1 = small ? 232 : 268;
    const radii = [];
    for (let i = 0; i < rows; i += 1) radii.push(r0 + (r1 - r0) * i / (rows - 1));
    const sum = radii.reduce((a, b) => a + b, 0);
    const raw = radii.map((r) => total * r / sum);
    const counts = raw.map(Math.floor);
    let left = total - counts.reduce((a, b) => a + b, 0);
    raw.map((x, i) => [x - counts[i], i]).sort((a, b) => b[0] - a[0]).forEach((p) => { if (left > 0) { counts[p[1]] += 1; left -= 1; } });
    const seats = [];
    radii.forEach((r, k) => {
      for (let j = 0; j < counts[k]; j += 1) seats.push([Math.PI - Math.PI * (j + 0.5) / counts[k], r]);
    });
    seats.sort((a, b) => (b[0] - a[0]) || (a[1] - b[1]));
    return seats.map((s) => [cx + s[1] * Math.cos(s[0]), cy - s[1] * Math.sin(s[0])]);
  }

  function chamberChart(c) {
    const W = 680, H = 320, small = c.total <= 100;
    const dot = small ? 10.3 : 5.6;
    const pos = seatLayout(c.total, W / 2, H - 22, small);
    const picks = c.pick || [];
    const box = el("div", "mv-chart");
    box.appendChild(el("div", "mv-label", c.title || "Roll call"));
    const said = el("p", "mv-seat");
    const describe = (i) => `${c.seats[i][2]} · ${VOTE_WORD[c.seats[i][1]]}`;
    said.textContent = picks.length ? picks.map(describe).join("; ")
      : `Tap a seat to see who it is. ${c.yea} for, ${c.nay} against.`;
    const s = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "mv-svg" });
    // The first time a roll call is drawn its seats appear one by one, left to
    // right, in under a second; after that, and for anyone who asked for less
    // motion (see the CSS), it is simply there. The finished chart is the same.
    const id = `${c.title}|${c.yea}|${c.nay}|${picks.join(",")}`;
    const fill = !DRAWN.has(id);
    DRAWN.add(id);
    if (fill) s.setAttribute("class", "mv-svg mv-fill");
    const each = Math.min(8, 880 / Math.max(pos.length, 1));
    pos.forEach((p, i) => {
      const seat = c.seats[i];
      const color = seat ? (PARTY_COLOR[seat[0]] || "#111") : "#dcdcd6";
      const vote = seat ? seat[1] : "";
      const picked = picks.indexOf(i) >= 0;
      const dim = picks.length === 1 && !picked;
      const circle = svgEl("circle", {
        cx: p[0].toFixed(1), cy: p[1].toFixed(1), r: (dot * (picked ? 1.9 : 1)).toFixed(1),
        fill: vote === "y" ? color : vote === "o" ? ABSTAIN : "#fff",
        stroke: vote === "o" ? ABSTAIN : color, "stroke-width": small ? 3 : 1.5, opacity: dim ? 0.22 : 1,
      });
      if (seat) {
        circle.appendChild(svgEl("title", {}, describe(i)));
        circle.style.cursor = "pointer";
        circle.addEventListener("click", () => { said.textContent = describe(i); });
      }
      if (fill) circle.style.animationDelay = `${Math.round(i * each)}ms`;
      s.appendChild(circle);
      if (picked) {
        const ring = svgEl("circle", { cx: p[0].toFixed(1), cy: p[1].toFixed(1), r: (dot * 1.9 + 6).toFixed(1),
          fill: "none", stroke: "#0b0b0b", "stroke-width": 3 });
        if (fill) ring.style.animationDelay = `${Math.round(i * each)}ms`;
        s.appendChild(ring);
      }
    });
    const t = c.tally || {};
    const count = (p) => (t[p] ? t[p].y + t[p].n + t[p].o : 0);
    const words = ["D", "I", "R"].filter(count).map((p) =>
      `${PARTY_NAME[p]}: ${t[p].y} for, ${t[p].n} against${t[p].o ? `, ${t[p].o} did not vote` : ""}`);
    s.setAttribute("role", "img");
    s.setAttribute("aria-label", `${c.title}. ${words.join(". ")}.`);
    const sides = el("div", "mv-sides");
    sides.append(el("span", "", ["D", "I"].filter(count).map((p) => `${PARTY_NAME[p]} ${count(p)}`).join(" · ")),
      el("span", "", count("R") ? `${PARTY_NAME.R} ${count("R")}` : ""));
    const key = el("div", "mv-key");
    [["#0b0b0b", "#0b0b0b", "Filled: voted for"], ["#fff", "#0b0b0b", "Outlined: voted against"],
      [ABSTAIN, ABSTAIN, "Grey: did not vote"], [PARTY_COLOR.D, PARTY_COLOR.D, "Democrat"],
      [PARTY_COLOR.R, PARTY_COLOR.R, "Republican"]].concat(count("I") ? [[PARTY_COLOR.I, PARTY_COLOR.I, "Independent"]] : [])
      .forEach((k) => {
        const item = el("span", "");
        const sw = el("i", "");
        sw.style.background = k[0];
        sw.style.borderColor = k[1];
        item.append(sw, document.createTextNode(k[2]));
        key.appendChild(item);
      });
    box.append(s, sides, said, key);
    return box;
  }

  function rulerChart(c) {
    const W = 400, H = c.gap ? 168 : 132, L = 26, R = 26, Y = 82;
    const X = (v) => L + (W - L - R) * (v - c.lo) / (c.hi - c.lo);
    const s = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "mv-svg", role: "img",
      "aria-label": c.markers.map((m) => m.label).filter(Boolean).join(". ") });
    if (c.band) {
      const a = X(Math.max(c.band[0], c.lo)), b = X(Math.min(c.band[1], c.hi));
      s.appendChild(svgEl("rect", { x: a.toFixed(1), y: Y - 22, width: Math.max(4, b - a).toFixed(1), height: 44, rx: 6,
        class: c.band[2] === "match" ? "mv-band-match" : "mv-band-claim" }));
    }
    s.appendChild(svgEl("line", { x1: L, x2: W - R, y1: Y, y2: Y, class: "mv-axis-line" }));
    (c.ticks || []).forEach((t) => {
      s.appendChild(svgEl("line", { x1: X(t[0]).toFixed(1), x2: X(t[0]).toFixed(1), y1: Y - 6, y2: Y + 6, class: "mv-tick" }));
      s.appendChild(svgEl("text", { x: X(t[0]).toFixed(1), y: Y + 24, "text-anchor": "middle", class: "mv-ax" }, t[1]));
    });
    const xs = c.markers.map((m) => X(m.value));
    c.markers.forEach((m, i) => {
      const x = xs[i];
      // Two markers close together lean their labels apart; near an edge, inward.
      const near = xs.some((o, j) => j !== i && Math.abs(o - x) < 170);
      let anchor = "middle";
      if (near) anchor = xs.some((o, j) => j !== i && o > x) ? "end" : "start";
      if (x < 100 && anchor !== "end") anchor = "start";
      if (x > W - 100 && anchor !== "start") anchor = "end";
      // Still too close to share a line: the claim's label drops to a second row.
      const tight = near && xs.some((o, j) => j !== i && Math.abs(o - x) < 60) && m.kind !== "official";
      const top = tight ? Y - 50 : Y - 32;
      if (m.kind === "line") {
        s.appendChild(svgEl("line", { x1: x.toFixed(1), x2: x.toFixed(1), y1: Y - 30, y2: Y + 10, class: "mv-dash" }));
        s.appendChild(svgEl("text", { x: x.toFixed(1), y: Y - 50, "text-anchor": anchor, class: "mv-lab" }, m.label));
        return;
      }
      s.appendChild(svgEl("line", { x1: x.toFixed(1), x2: x.toFixed(1), y1: top + 5, y2: Y - 10, class: "mv-tick" }));
      s.appendChild(svgEl("circle", { cx: x.toFixed(1), cy: Y, r: 8.5, class: m.kind === "official" ? "mv-dot-official" : "mv-dot-claim" }));
      s.appendChild(svgEl("text", { x: x.toFixed(1), y: top, "text-anchor": anchor,
        class: m.kind === "official" ? "mv-lab mv-b" : "mv-lab" }, m.label));
    });
    if (c.gap) {
      const a = X(c.gap.a), b = X(c.gap.b);
      s.appendChild(svgEl("path", { d: `M${a.toFixed(0)} ${Y + 36} V${Y + 46} H${b.toFixed(0)} V${Y + 36}`, class: "mv-gap" }));
      const mid = Math.min(Math.max((a + b) / 2, 70), W - 70);
      s.appendChild(svgEl("text", { x: mid.toFixed(0), y: Y + 66, "text-anchor": "middle", class: "mv-lab mv-gap-t" }, c.gap.label));
    }
    const box = el("div", "mv-chart");
    box.appendChild(el("div", "mv-label", "Claim and record, to scale"));
    box.appendChild(s);
    return box;
  }

  function trendChart(c) {
    const pts = c.points;
    const second = c.second && c.second.points && c.second.points.length >= 6 ? c.second.points : null;
    const newest = pts[pts.length - 1][0];
    // A label on the newest point sits to its right, so the line never runs through it.
    const endMark = (c.marks || []).find((m) => m.at === newest);
    const W = 400, H = 176, L = 8, T = 26, B = 24;
    const R = endMark ? Math.min(124, 16 + endMark.label.length * 6.3) : 12;
    const all = pts.map((p) => p[1]).concat(second ? second.map((p) => p[1]) : []);
    let lo = Math.min(...all), hi = Math.max(...all);
    if (hi === lo) { hi += 1; lo -= 1; }
    const padV = (hi - lo) * 0.08;
    lo -= padV; hi += padV;
    const index = {};
    pts.forEach((p, i) => { index[p[0]] = i; });
    const X = (i) => L + (W - L - R) * i / (pts.length - 1);
    const Yv = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
    const path = (list) => list.map((p) => `${X(index[p[0]] !== undefined ? index[p[0]] : 0).toFixed(1)},${Yv(p[1]).toFixed(1)}`).join(" ");
    const vals = pts.map((p) => p[1]);
    const iLo = vals.indexOf(Math.min(...vals)), iHi = vals.indexOf(Math.max(...vals));
    const last = pts[pts.length - 1];
    const facts = `From ${monthLabel(pts[0][0])} to ${monthLabel(last[0])}: low ${unitValue(vals[iLo], c.unit)} (${monthLabel(pts[iLo][0])}), `
      + `high ${unitValue(vals[iHi], c.unit)} (${monthLabel(pts[iHi][0])}), latest ${unitValue(last[1], c.unit)}`;
    const s = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "mv-svg", role: "img", "aria-label": `${c.title}. ${facts}.` });
    s.appendChild(svgEl("line", { x1: L, x2: W - R, y1: H - B, y2: H - B, class: "mv-grid" }));
    if (c.shade && index[c.shade[0]] !== undefined) {
      const a = X(index[c.shade[0]]), b = X(index[c.shade[1]] !== undefined ? index[c.shade[1]] : pts.length - 1);
      s.appendChild(svgEl("rect", { x: a.toFixed(1), y: T, width: Math.max(4, b - a).toFixed(1), height: H - T - B, class: "mv-shade" }));
    }
    if (second) s.appendChild(svgEl("polyline", { class: "mv-line mv-line-2", points: path(second.filter((p) => index[p[0]] !== undefined)) }));
    const from = c.bold_from && index[c.bold_from] !== undefined ? index[c.bold_from] : -1;
    if (from > 0) {
      s.appendChild(svgEl("polyline", { class: "mv-line mv-line-before", points: path(pts.slice(0, from + 1)) }));
      s.appendChild(svgEl("polyline", { class: "mv-line mv-line-heavy", points: path(pts.slice(from)) }));
    } else {
      s.appendChild(svgEl("polyline", { class: "mv-line", points: path(pts) }));
    }
    (c.marks || []).forEach((m) => {
      const i = index[m.at];
      if (i === undefined) return;
      const x = X(i), y = Yv(pts[i][1]);
      s.appendChild(svgEl("circle", { cx: x.toFixed(1), cy: y.toFixed(1), r: m.kind === "mark" ? 6 : 4.5,
        class: m.kind === "mark" ? "mv-dot-mark" : "mv-dot-official" }));
      if (m === endMark) {
        s.appendChild(svgEl("text", { x: (x + 10).toFixed(1), y: (y + 4).toFixed(1), class: "mv-lab" }, m.label));
        return;
      }
      // The label goes on the side the line is falling away from, and stays inside the drawing.
      const width = m.label.length * 6.4;
      const falling = pts[i + 1] ? pts[i + 1][1] < pts[i][1] : true;
      if (c.shade && (c.marks || []).length === 2) {
        // The two ends of a shaded span: the start reads under and to the right, the end over and to the left.
        const first = m === c.marks[0];
        s.appendChild(svgEl("text", { x: (x + (first ? 8 : -8)).toFixed(1), y: (y + (first ? 20 : -13)).toFixed(1),
          "text-anchor": first ? "start" : "end", class: "mv-lab" }, m.label));
        return;
      }
      let end = !falling;
      if (x + 9 + width > W - 4) end = true;
      if (x - 9 - width < 4) end = false;
      // Near the top it goes under the point; in the bottom third, under too, clear of the line above it.
      const below = y < T + 18 || y > T + (H - T - B) * 0.66;
      s.appendChild(svgEl("text", { x: (x + (end ? -9 : 9)).toFixed(1), y: (y + (below ? 19 : -10)).toFixed(1),
        "text-anchor": end ? "end" : "start", class: "mv-lab" }, m.label));
    });
    s.appendChild(svgEl("text", { x: L, y: H - 6, class: "mv-ax" }, monthLabel(pts[0][0], true)));
    s.appendChild(svgEl("text", { x: W - R, y: H - 6, "text-anchor": "end", class: "mv-ax" }, monthLabel(last[0], true)));
    if (c.shade && index[c.shade[0]] !== undefined && !(c.marks || []).length) {
      const mid = (X(index[c.shade[0]]) + X(index[c.shade[1]] !== undefined ? index[c.shade[1]] : pts.length - 1)) / 2;
      s.appendChild(svgEl("text", { x: Math.min(Math.max(mid, 30), W - 30).toFixed(1), y: T - 8, "text-anchor": "middle", class: "mv-lab" },
        c.shade[0].slice(0, 4)));
    }
    const box = el("div", "mv-chart");
    box.appendChild(el("div", "mv-label", c.title || "Over time"));
    box.appendChild(s);
    if (c.delta) {
      const d = el("div", "mv-delta");
      d.append(el("b", "", c.delta.big), el("span", "", c.delta.small));
      box.appendChild(d);
    }
    if (second) {
      const key = el("div", "mv-key");
      [["#0b0b0b", c.first_label || c.title], ["#d81e28", c.second.label]].forEach((k) => {
        const item = el("span", "");
        const sw = el("i", "");
        sw.style.background = k[0];
        sw.style.borderColor = k[0];
        item.append(sw, document.createTextNode(k[1]));
        key.appendChild(item);
      });
      box.appendChild(key);
    }
    box.appendChild(el("p", "mv-chart-key", `${facts}.${c.source ? ` Source: ${c.source}.` : ""}`));
    return box;
  }

  function sparkline(points) {
    const W = 200, H = 56;
    const vals = points.map((p) => p[1]);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi === lo) { hi += 1; lo -= 1; }
    const s = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "mv-spark", "aria-hidden": "true" });
    s.appendChild(svgEl("polyline", { class: "mv-line", points: points.map((p, i) =>
      `${(6 + 188 * i / (points.length - 1)).toFixed(1)},${(50 - 44 * (p[1] - lo) / (hi - lo)).toFixed(1)}`).join(" ") }));
    return s;
  }

  function snapshotChart(c) {
    const box = el("div", "mv-chart mv-snap");
    c.tiles.forEach((t) => {
      const tile = el("div", "mv-snap-t");
      tile.append(el("span", "", t.label), el("b", "", t.value), el("em", "", t.when));
      if (t.points && t.points.length >= 6) tile.appendChild(sparkline(t.points));
      box.appendChild(tile);
    });
    return box;
  }

  function stepsChart(c) {
    const box = el("div", "mv-chart");
    box.appendChild(el("div", "mv-label", "The journey"));
    const list = el("ol", "mv-steps");
    c.steps.forEach((st, i) => {
      const li = el("li", st.done ? "mv-step mv-on" : "mv-step");
      if (i === c.steps.length - 1) li.classList.add("mv-last");
      li.append(el("b", "", st.label), el("span", "", st.detail));
      list.appendChild(li);
    });
    box.appendChild(list);
    return box;
  }

  function labelChart(c) {
    const box = el("div", "mv-chart mv-labelcard");
    const head = el("div", "mv-lh");
    head.append(el("b", "", c.name), el("span", "", c.sub));
    box.appendChild(head);
    (c.on || []).forEach((x) => { const p = el("p", "mv-on-label"); p.append(el("i", "", "On the label"), el("span", "", x)); box.appendChild(p); });
    (c.off || []).forEach((x) => { const p = el("p", "mv-off-label"); p.append(el("i", "", "Not on the label"), el("span", "", x)); box.appendChild(p); });
    return box;
  }

  function documentChart(c) {
    const box = el("div", "mv-chart mv-paper");
    box.appendChild(el("span", "mv-kicker", c.kicker));
    box.appendChild(el("b", "", c.title));
    const p = el("p", "");
    p.appendChild(el("mark", "", c.marked));
    box.append(p, el("em", "", c.date));
    [100, 82, 100, 58].forEach((w) => { const r = el("div", "mv-rule"); r.style.width = `${w}%`; box.appendChild(r); });
    return box;
  }

  function nutritionChart(c) {
    const box = el("div", "mv-chart mv-nf");
    box.appendChild(el("h4", "", "Nutrition Facts"));
    box.appendChild(el("p", "", `${c.portion} · USDA FoodData Central`));
    box.appendChild(el("div", "mv-nf-bar"));
    const cal = el("div", "mv-nf-cal");
    const name = c.nutrient ? c.nutrient.charAt(0).toUpperCase() + c.nutrient.slice(1) : "Amount";
    cal.append(el("span", "", name), el("b", "", String(c.official_shown).replace(/\s*calories$/i, "")));
    box.append(cal, el("div", "mv-nf-bar mv-thin"));
    if (c.claim) {
      const most = Math.max(c.claim, c.official) || 1;
      [["USDA", c.official, c.official_shown, ""], ["Claim", c.claim, c.claim_shown, " mv-claimbar"]].forEach((r) => {
        const row = el("div", "mv-cmp");
        const bar = el("i", `mv-cbar${r[3]}`);
        bar.style.width = `${Math.max(2, 100 * r[1] / most).toFixed(1)}%`;
        const track = el("span", "mv-track");
        track.appendChild(bar);
        row.append(el("span", "", r[0]), track, el("em", "", r[2]));
        box.appendChild(row);
      });
    }
    return box;
  }

  function slopeChart(c) {
    const W = 400, H = 170;
    const a = c.points[0], b = c.points[1];
    const lo = Math.min(a.value, b.value), hi = Math.max(a.value, b.value);
    const Yv = (v) => (hi === lo ? H / 2 : 42 + (H - 96) * (1 - (v - lo) / (hi - lo)));
    const s = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "mv-svg", role: "img",
      "aria-label": `${a.when}: ${a.official}. ${b.when}: ${b.official}.` });
    s.appendChild(svgEl("line", { x1: 90, y1: Yv(a.value), x2: 310, y2: Yv(b.value), class: "mv-line" }));
    [[a, 90], [b, 310]].forEach((p) => {
      const y = Yv(p[0].value);
      s.appendChild(svgEl("circle", { cx: p[1], cy: y, r: 8.5, class: p[0].ok ? "mv-dot-official" : "mv-dot-wrong" }));
      s.appendChild(svgEl("text", { x: p[1], y: y - 16, "text-anchor": "middle", class: "mv-lab mv-b" }, p[0].official));
      s.appendChild(svgEl("text", { x: p[1], y: y + 28, "text-anchor": "middle", class: "mv-ax" },
        `${p[0].when} \u00b7 claim ${p[0].claim} ${p[0].ok ? "\u2713" : "\u2715"}`));
    });
    const box = el("div", "mv-chart");
    box.appendChild(el("div", "mv-label", "From one number to another"));
    box.appendChild(s);
    return box;
  }

  // Where each state sits on the grid of the country: [row, column].
  const STATE_GRID = { AK: [0, 0], ME: [0, 11], WI: [1, 6], VT: [1, 10], NH: [1, 11], WA: [2, 1], ID: [2, 2], MT: [2, 3],
    ND: [2, 4], MN: [2, 5], IL: [2, 6], MI: [2, 7], NY: [2, 9], MA: [2, 10], OR: [3, 1], NV: [3, 2], WY: [3, 3],
    SD: [3, 4], IA: [3, 5], IN: [3, 6], OH: [3, 7], PA: [3, 8], NJ: [3, 9], CT: [3, 10], RI: [3, 11], CA: [4, 1],
    UT: [4, 2], CO: [4, 3], NE: [4, 4], MO: [4, 5], KY: [4, 6], WV: [4, 7], VA: [4, 8], MD: [4, 9], DE: [4, 10],
    AZ: [5, 2], NM: [5, 3], KS: [5, 4], AR: [5, 5], TN: [5, 6], NC: [5, 7], SC: [5, 8], DC: [5, 9], OK: [6, 4],
    LA: [6, 5], MS: [6, 6], AL: [6, 7], GA: [6, 8], HI: [7, 0], TX: [7, 4], FL: [7, 9] };

  /** One figure for every state and D.C.: darker is higher. */
  function statesChart(c) {
    const cells = c.cells.filter((x) => STATE_GRID[x[0]]);
    const shown = (v) => unitValue(v, c.unit);
    const values = cells.map((x) => x[2]);
    const lo = Math.min(...values), hi = Math.max(...values);
    const box = el("div", "mv-chart");
    box.appendChild(el("div", "mv-label", c.title || "By state"));
    const s = svgEl("svg", { viewBox: "0 0 680 316", class: "mv-svg", role: "img" });
    const said = el("p", "mv-seat");
    const line = (x) => `${x[1]}: ${shown(x[2])}`;
    const picks = c.pick || [];
    const rects = {};
    const mark = (codes) => Object.keys(rects).forEach((ab) => {
      const on = codes.indexOf(ab) >= 0;
      rects[ab].setAttribute("stroke", on ? "#ffe58a" : "none");
      rects[ab].setAttribute("stroke-width", on ? 5 : 0);
    });
    cells.forEach((x) => {
      const at = STATE_GRID[x[0]];
      const shade = 0.08 + 0.82 * (hi > lo ? (x[2] - lo) / (hi - lo) : 0.5);
      const px = 20 + at[1] * 54, py = 8 + at[0] * 38;
      const g = svgEl("g", { class: "mv-cell" });
      const rect = svgEl("rect", { x: px, y: py, width: 50, height: 34, rx: 6, fill: `rgba(11,11,11,${shade.toFixed(2)})`,
        stroke: "none", "stroke-width": 0 });
      rects[x[0]] = rect;
      g.append(rect, svgEl("text", { x: px + 25, y: py + 22, "text-anchor": "middle", class: "mv-st",
        fill: shade > 0.5 ? "#fff" : "#0b0b0b" }, x[0]));
      g.appendChild(svgEl("title", {}, line(x)));
      g.addEventListener("click", () => { said.textContent = line(x); mark([x[0]]); });
      s.appendChild(g);
    });
    mark(picks);
    const byCode = {};
    cells.forEach((x) => { byCode[x[0]] = x; });
    const top = cells.reduce((a, b) => (b[2] > a[2] ? b : a)), bottom = cells.reduce((a, b) => (b[2] < a[2] ? b : a));
    const us = c.us !== null && c.us !== undefined ? `United States: ${shown(c.us)}` : "";
    said.textContent = picks.length ? picks.filter((ab) => byCode[ab]).map((ab) => line(byCode[ab])).join("; ")
      : "Tap a state to see its figure.";
    // The same facts in words: the ends of the range, the country, and every state from the highest down.
    s.setAttribute("aria-label", [c.title, `Highest: ${line(top)}`, `Lowest: ${line(bottom)}`, us,
      `All, highest first: ${cells.slice().sort((a, b) => b[2] - a[2]).map(line).join(", ")}`].filter(Boolean).join(". ") + ".");
    const scale = el("div", "mv-scale");
    scale.append(el("span", "", shown(lo)), el("i", ""), el("span", "", shown(hi)),
      el("em", "", [c.when, us, c.source, "Darker is higher."].filter(Boolean).join(" \u00b7 ")));
    box.append(s, scale, said);
    return box;
  }

  const CHARTS = { states: statesChart, chamber: chamberChart, ruler: rulerChart, trend: trendChart, snapshot: snapshotChart,
    steps: stepsChart, label: labelChart, document: documentChart, nutrition: nutritionChart, slope: slopeChart };

  /** A chart for the answer, when the API sent one this file knows how to draw. */
  function chartBox(c) {
    try {
      if (c && typeof c === "object" && CHARTS[c.kind]) return CHARTS[c.kind](c);
    } catch (e) { /* a chart is never worth a broken card */ }
    return null;
  }

  /** Buttons that each run a further check: the records the words could mean, or where to go next. */
  function chipsBox(list, cls, heading, opts) {
    const items = (list || []).filter((c) => c && c.label && c.query);
    if (!items.length) return null;
    const box = el("div", cls);
    if (heading) box.appendChild(el("div", "mv-label", heading));
    items.forEach((c) => {
      if (typeof opts.onChoose !== "function") { box.appendChild(el("p", "mv-choice-t", c.label)); return; }
      const b = el("button", "mv-choice", c.label);
      b.type = "button";
      b.addEventListener("click", () => opts.onChoose(c.query));
      box.appendChild(b);
    });
    return box;
  }

  // "My senators": the reader's state is asked for once and kept in this
  // browser only (the page's own storage; nothing is sent anywhere). It
  // reaches the service only as words in a question ("Texas senators").
  const STATE_NAMES = ["Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware",
    "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana", "Maine",
    "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada",
    "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma",
    "Oregon", "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont",
    "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming"];
  const STATE_KEY = "mirador_state";
  // The same words backend/services/votes.py reads (MY_SENATORS).
  const MY_SENATORS = /\bmy\s+(?:own\s+)?(?:(?:home\s+)?state(?:['\u2019]s|s)?\s+)?(?:two\s+|2\s+)?(?:u\.?s\.?\s+)?senators?\b/i;
  const ANY_STATE = new RegExp(`\\b(?:${STATE_NAMES.join("|")})\\b`, "i");
  function myState() {
    try {
      const s = global.localStorage ? global.localStorage.getItem(STATE_KEY) : "";
      return STATE_NAMES.indexOf(s) >= 0 ? s : "";
    } catch (e) { return ""; }
  }
  function setMyState(name) {
    try {
      if (STATE_NAMES.indexOf(name) >= 0) global.localStorage.setItem(STATE_KEY, name);
      else global.localStorage.removeItem(STATE_KEY);
    } catch (e) { /* storage switched off: the state is asked for each time */ }
  }
  /**
   * What to send for what was typed: "my senators" becomes the remembered
   * state's senators. { text, state } with state "" when nothing was changed.
   * What the person typed is never rewritten where they can see it.
   */
  function personal(text) {
    const t = String(text || "");
    const state = myState();
    const m = MY_SENATORS.exec(t);
    if (!state || !m || t.length > 300 || ANY_STATE.test(t.slice(0, m.index) + " " + t.slice(m.index + m[0].length))) {
      return { text: t, state: "" };
    }
    return { text: t.slice(0, m.index) + `${state} senators` + t.slice(m.index + m[0].length), state };
  }

  /** "Which state is yours?": a small picker, in the place and the style of the choices. */
  function stateAsk(ask, opts) {
    if (!ask || ask.kind !== "state" || !ask.query || typeof opts.onChoose !== "function") return null;
    const box = el("div", "mv-choices");
    const label = el("label", "mv-label", ask.label || "Your state");
    const row = el("div", "mv-pick");
    const select = el("select", "");
    select.id = `mv-state-${Math.random().toString(36).slice(2, 8)}`;
    label.htmlFor = select.id;
    const none = el("option", "", "Choose a state");
    none.value = "";
    select.appendChild(none);
    STATE_NAMES.forEach((name) => { const o = el("option", "", name); o.value = name; select.appendChild(o); });
    const go = el("button", "mv-btn", "Show my senators");
    go.type = "button";
    go.disabled = true;
    select.addEventListener("change", () => { go.disabled = !select.value; });
    go.addEventListener("click", () => {
      if (!select.value) return;
      setMyState(select.value);
      opts.onChoose(ask.query);
    });
    row.append(select, go);
    box.append(label, row);
    return box;
  }

  function displayOf(r) {
    if (r && r.display && r.display.verdict) return r.display;
    const label = (r && (r.verdict_detail || r.verdict)) || "Can't verify";
    const key = r && r.degraded ? "unavailable" : label.toLowerCase().replace(/\s+/g, "-");
    return { verdict: { key, label: r && r.degraded ? "Couldn't check" : label },
      summary: (r && (r.headline || r.summary)) || "", comparisons: [], notes: [], sources: [] };
  }

  /**
   * A claim check.
   * opts: { onRecheck(): void } adds "Check again" (for saved results).
   */
  function render(result, opts) {
    opts = opts || {};
    const d = displayOf(result);
    const key = d.verdict.key || "no-verdict";
    const root = el("div", "mv");
    root.setAttribute("role", "region");
    root.setAttribute("aria-label", d.verdict.label);

    const comps = (d.comparisons || []).filter((c) => c.official);
    const alertBody = [];
    // A figure with nothing claimed against it (a lookup, a trend): the summary is the answer.
    const charts = (d.charts || []).map(chartBox).filter(Boolean);
    // A direction or a snapshot: the summary carries the comparison, so it is the answer shown.
    const told = charts.length > 0 && d.charts[0].kind !== "ruler";
    if (comps.length === 1) alertBody.push((!told && relationText(comps[0])) || d.summary);
    else if (comps.length > 1) {
      comps.filter((c) => c.relation === "off" || c.relation === "within")
        .forEach((c) => alertBody.push(`${c.label}: ${relationText(c)}`));
    } else alertBody.push(d.summary);
    if (d.reason && d.reason.next) alertBody.push(d.reason.next);
    root.appendChild(alertBox(key, d.verdict.label, alertBody));
    if (d.revision && d.revision.text) {
      const rev = el("p", "mv-rev", d.revision.text);
      rev.dataset.verdict = key;
      root.appendChild(rev);
    }

    const pick = chipsBox(d.choices, "mv-choices", "", opts);
    if (pick) root.appendChild(pick);
    const whose = stateAsk(d.ask, opts);
    if (whose) root.appendChild(whose);
    const chips = readingChips(d);
    if (comps.length === 1 && !pick) {
      const c = comps[0];
      const sec = el("div", "mv-sec");
      sec.append(el("div", "mv-label", d.revision ? "Official figure today" : "Official figure"),
        el("p", c.official.length > 16 ? "mv-fig mv-long" : "mv-fig", c.official),
        chips || el("p", "mv-what", describe(c)));
      const ex = excerptBox(c.excerpt);
      if (ex) sec.appendChild(ex);
      root.appendChild(sec);
    } else if (comps.length > 1) {
      const sec = el("div", "mv-sec");
      const table = el("table", "mv-table");
      const head = el("tr");
      ["", "Official", "Claim"].forEach((h) => head.appendChild(el("th", "", h)));
      table.appendChild(head);
      comps.forEach((c) => {
        const tr = el("tr");
        tr.append(el("td", "", c.label || c.period), el("td", "", c.official), el("td", "", c.claim));
        table.appendChild(tr);
      });
      const first = comps[0];
      sec.append(table, chips || el("p", "mv-what", [first.measure, first.place, first.basis].filter(Boolean).join(", ")));
      comps.slice(0, 2).forEach((c) => { const ex = excerptBox(c.excerpt); if (ex) sec.appendChild(ex); });
      root.appendChild(sec);
    } else if (d.reported_value) {
      const sec = el("div", "mv-sec");
      // The model's own description of the publisher is not shown: the pages
      // themselves are linked under Sources.
      sec.append(el("div", "mv-label", "Figure found by web search"),
        el("p", d.reported_value.length > 16 ? "mv-fig mv-long" : "mv-fig", d.reported_value));
      root.appendChild(sec);
    }
    if (!comps.length) {
      const q = quoteBox(d);
      if (q) root.appendChild(q);
    }

    charts.forEach((c) => root.appendChild(c));
    (d.notes || []).slice(0, 2).forEach((n) => root.appendChild(el("p", "mv-note", n)));
    if (opts.myState && opts.myState.state && charts.length) {
      // "My senators" was read as the remembered state's: say so, and let it be changed.
      const mine = el("p", "mv-note mv-mine", `\u201cMy senators\u201d was read as ${opts.myState.state}\u2019s. `
        + "Your state is kept on this device only.");
      if (typeof opts.myState.again === "function") {
        const change = el("button", "mv-linkbtn", "Change state");
        change.type = "button";
        change.addEventListener("click", () => { setMyState(""); opts.myState.again(); });
        mine.appendChild(change);
      }
      root.appendChild(mine);
    }

    const src = sourceLine(d);
    const share = shareButton(d);
    // How sure the answer is, and when it was checked: official figures get revised.
    const meta = [d.confidence && d.confidence.tier ? `${d.confidence.tier} confidence. ${d.confidence.text || ""}`.trim() : "",
      shortDate(d.checked_on) ? `Checked ${shortDate(d.checked_on)}.` : ""].filter(Boolean).join(" ");
    if (src || d.citation || opts.onRecheck || share || (meta && key !== "no-verdict" && key !== "unavailable")) {
      const foot = el("div", "mv-foot");
      if (src) foot.appendChild(src);
      if (meta && key !== "no-verdict" && key !== "unavailable") foot.appendChild(el("p", "mv-meta", meta));
      if (d.method && d.method.kind === "dataset") {
        foot.appendChild(el("p", "mv-how", "Matched to the agency's series; the figure comes straight from its data."));
      }
      const actions = d.citation ? citeButton(d.citation, d.citation_html) : el("div", "mv-actions");
      if (share) actions.appendChild(share);
      if (typeof opts.onEdit === "function" && chips) {
        const edit = el("button", "mv-linkbtn", "Not what you meant?");
        edit.type = "button";
        edit.title = "Edit the claim: name the measure, place or period you mean.";
        edit.addEventListener("click", () => opts.onEdit());
        actions.appendChild(edit);
      }
      if (typeof opts.onRecheck === "function") {
        const again = el("button", "mv-linkbtn", "Check again");
        again.type = "button";
        again.title = "This result was saved earlier today.";
        again.addEventListener("click", () => opts.onRecheck());
        actions.appendChild(again);
      }
      if (actions.childNodes.length) foot.appendChild(actions);
      root.appendChild(foot);
    }
    const onward = chipsBox(d.next, "mv-choices mv-next", "Keep going", opts);
    if (onward) root.appendChild(onward);
    const fc = factChecks(d);
    if (fc) root.appendChild(fc);
    return root;
  }

  const TALLY_WORDS = { "supported": "supported", "mostly-accurate": "mostly accurate",
    "contradicted": "contradicted", "misleading": "misleading", "no-verdict": "can't verify",
    "unavailable": "couldn't check" };
  const TALLY_ORDER = ["contradicted", "misleading", "mostly-accurate", "supported", "no-verdict", "unavailable"];

  /** What a claim's answer rests on, in one line. */
  function oneLine(d) {
    if (d.revision && d.revision.text) return d.revision.text;
    // With no verdict, the reason is the answer; a figure beside it would read as one.
    const key = (d.verdict && d.verdict.key) || "no-verdict";
    if ((key === "no-verdict" || key === "unavailable") && d.reason && d.reason.why) return d.reason.why;
    const comps = (d.comparisons || []).filter((c) => c.official);
    if (comps.length === 1) {
      const c = comps[0];
      return [`${c.source || "Official figure"}: ${c.official}`, c.context].filter(Boolean).join(" \u00b7 ");
    }
    if (d.reason && d.reason.why) return d.reason.why;
    const first = String(d.summary || "").split(/(?<=[.!?])\s/)[0];
    return first.length > 140 ? `${first.slice(0, 137)}\u2026` : first;
  }

  /**
   * A passage checked claim by claim (POST /v2/check).
   * opts: { onDeeper(claim): Promise<result> } runs the full check for one
   * claim the free data could not settle; every option of render() applies
   * to the claim cards too.
   */
  function renderPassage(check, opts) {
    opts = opts || {};
    const entries = ((check && check.claims) || []).map((e) => Object.assign({}, e));
    // One claim someone typed is shown as its own card; a page keeps its list.
    if (entries.length === 1 && !(check && check.page)) return render(entries[0].result, opts);
    const root = el("div", "mv");
    root.setAttribute("role", "region");
    const open = new Set();

    const draw = () => {
      const counts = {};
      entries.forEach((e) => {
        const k = displayOf(e.result).verdict.key || "no-verdict";
        counts[k] = (counts[k] || 0) + 1;
      });
      const head = el("div", "mv-tally");
      const n = entries.length;
      const page = check && check.page;
      head.appendChild(el("p", "mv-tally-h", n ? `${n} claim${n === 1 ? "" : "s"} checked` : "Nothing to check here"));
      if (page) {
        // A page checked by its address: say which page, and link it.
        const from = el("p", "mv-page");
        // Its own date, when it gives one: a month it names without a year
        // was read against that day.
        const dated = shortDate(page.published);
        from.append(document.createTextNode("On "), link(page.url, page.title || page.host),
          document.createTextNode((page.title ? ` (${page.host})` : "") + (dated ? `, dated ${dated}` : "")));
        head.appendChild(from);
      }
      const parts = check && check.passage && check.passage.kind === "passage" ? check.passage.parts : null;
      if (n && Array.isArray(parts) && parts.some((x) => x && entries[x.claim])) {
        // The passage as it was written, each checked claim underlined in the
        // colour of its verdict. This is the card's own copy of the text:
        // nothing is ever marked on the page it came from.
        const pass = el("p", "mv-pass");
        parts.forEach((x) => {
          const e = x && typeof x.claim === "number" ? entries[x.claim] : null;
          if (!e) { pass.appendChild(document.createTextNode(String((x && x.text) || ""))); return; }
          const v = displayOf(e.result).verdict;
          const u = el("u", "", x.text);
          u.dataset.verdict = v.key || "no-verdict";
          u.tabIndex = 0;
          u.setAttribute("role", "button");
          u.setAttribute("aria-label", `${x.text}: ${v.label}. Open this claim.`);
          u.title = v.label;
          const show = () => {
            open.add(x.claim);
            draw();
            const li = root.querySelectorAll(".mv-claims > li")[x.claim];
            const sum = li && li.querySelector("summary");
            if (sum && sum.focus) sum.focus();
            if (li && li.scrollIntoView) li.scrollIntoView({ block: "nearest" });
          };
          u.addEventListener("click", show);
          u.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); show(); } });
          pass.appendChild(u);
        });
        head.appendChild(pass);
        const bar = el("div", "mv-bar");
        bar.setAttribute("aria-hidden", "true"); // the list under it says the same in words
        TALLY_ORDER.filter((k) => counts[k]).forEach((k) => {
          const seg = el("i", "");
          seg.dataset.verdict = k;
          seg.style.flex = `${counts[k]} 1 0`;
          bar.appendChild(seg);
        });
        head.appendChild(bar);
      }
      const unsettled = (check && check.unsettled) || 0;
      if (!n) head.appendChild(el("p", "mv-alert-b", page
        ? (unsettled ? "Nothing on that page could be settled from official data."
          : "No sentence on that page states a figure that official data covers.")
        : "No sentence here states a figure that official data covers."));
      const ul = el("ul", "mv-tally-l");
      ul.setAttribute("aria-label", "How the claims fell");
      TALLY_ORDER.filter((k) => counts[k]).forEach((k) => {
        const li = el("li", "", `${counts[k]} ${TALLY_WORDS[k]}`);
        li.dataset.verdict = k;
        ul.appendChild(li);
      });
      if (ul.childNodes.length) head.appendChild(ul);
      root.setAttribute("aria-label", n ? `${n} claims checked` : "Nothing to check");

      const list = el("ol", "mv-claims");
      entries.forEach((e, i) => {
        const d = displayOf(e.result);
        const key = d.verdict.key || "no-verdict";
        const li = el("li");
        const det = el("details");
        det.open = open.has(i);
        det.addEventListener("toggle", () => { if (det.open) open.add(i); else open.delete(i); });
        const sum = el("summary");
        const v = el("span", "mv-claim-v", d.verdict.label);
        v.dataset.verdict = key;
        sum.append(v, el("span", "mv-claim-t", `\u201c${e.span || e.claim}\u201d`),
          el("span", "mv-claim-s", oneLine(d)));
        const body = el("div", "mv-claim-b");
        if (e.claim && e.span && e.claim !== e.span) {
          // What was written in, and where it came from: nothing is settled out of sight.
          const added = (e.inherited || []).filter(Boolean).join("; ");
          body.appendChild(el("p", "mv-note", `Checked as: \u201c${e.claim}\u201d`
            + (added ? ` Filled in: ${added}.` : "")));
        }
        body.appendChild(render(e.result, opts));
        if (e.deeper && typeof opts.onDeeper === "function") {
          const more = el("button", "mv-btn mv-btn-outline", "Search further");
          more.type = "button";
          more.title = "Search the government datasets, then published sources, for this one claim.";
          more.addEventListener("click", async () => {
            more.disabled = true;
            more.textContent = "Searching\u2026";
            try {
              const result = await opts.onDeeper(e.claim);
              if (result) { e.result = result; e.deeper = false; }
            } catch (err) {
              e.result = { display: { verdict: { key: "unavailable", label: "Couldn't check" },
                summary: (err && err.message) || "Something went wrong.", comparisons: [], notes: [], sources: [] } };
            }
            open.add(i);
            draw();
          });
          const wrap = el("div", "mv-actions");
          wrap.appendChild(more);
          body.appendChild(wrap);
        }
        det.append(sum, body);
        li.appendChild(det);
        list.appendChild(li);
      });

      const out = [head];
      if (n) out.push(list);
      if (unsettled) out.push(el("p", "mv-note",
        `${unsettled} more sentence${unsettled === 1 ? "" : "s"} with figures could not be settled from official data.`
        + " Highlight one and check it on its own to search further."));
      if (check && check.truncated) out.push(el("p", "mv-note", page
        ? `The page holds more. Only the first ${n} claims were checked.`
        : `Only the first ${n} claims were checked. Highlight less text to check the rest.`));
      root.replaceChildren(...out);
    };
    draw();
    return root;
  }

  /** One official figure (a lookup). opts: { onSuggest(query) } */
  function renderLookup(r, opts) {
    opts = opts || {};
    const root = el("div", "mv");
    if (!r || !r.ok) {
      const sugg = ((r && r.suggestions) || []).slice(0, 3);
      const box = alertBox("no-verdict", "No official figure found",
        (r && r.headline) || "No official series matches that search.");
      if (sugg.length && typeof opts.onSuggest === "function") {
        const p = el("p", "mv-alert-b", "Try: ");
        sugg.forEach((s, i) => {
          const b = el("button", "mv-linkbtn", s.example);
          b.type = "button";
          b.addEventListener("click", () => opts.onSuggest(s.example));
          p.appendChild(b);
          if (i < sugg.length - 1) p.appendChild(document.createTextNode(", "));
        });
        box.appendChild(p);
      }
      if (r && r.deeper) box.appendChild(el("p", "mv-alert-b",
        "Press Enter to search all the government datasets for it."));
      root.appendChild(box);
      return root;
    }
    const c = r.citations || {};
    // attribution reads "BLS, Texas, 2023 annual average": agency, then context.
    const attr = c.attribution || "";
    const cut = attr.indexOf(", ");
    const context = cut > 0 ? attr.slice(cut + 2) : "";
    const sec = el("div");
    const value = c.value || r.value || "";
    sec.append(el("div", "mv-label", r.label || "Official figure"),
      el("p", value.length > 16 ? "mv-fig mv-long" : "mv-fig", value));
    if (context) sec.appendChild(el("p", "mv-what", context));
    root.appendChild(sec);
    if (c.caveat) root.appendChild(el("p", "mv-note", c.caveat));
    if (r.note) root.appendChild(el("p", "mv-note", r.note));
    const foot = el("div", "mv-foot");
    if (safeUrl(c.url)) {
      const p = el("p", "mv-src", "Source: ");
      p.appendChild(link(c.url, c.agency || "official data"));
      foot.appendChild(p);
    }
    if (c.note) foot.appendChild(citeButton(c.note, c.note_html));
    root.appendChild(foot);
    return root;
  }

  function loading() {
    const root = el("div", "mv");
    root.setAttribute("role", "status");
    const t = el("p", "mv-loading", "Checking official data…");
    root.appendChild(t);
    setTimeout(() => {
      if (root.isConnected) t.textContent = "Searching published sources. This can take up to 15 seconds.";
    }, 2500);
    return root;
  }

  function error(message, opts) {
    opts = opts || {};
    const root = el("div", "mv");
    root.appendChild(alertBox("unavailable", "Couldn't check", message || "Something went wrong."));
    if (typeof opts.onRetry === "function") {
      const foot = el("div", "mv-foot");
      const b = el("button", "mv-btn mv-btn-outline", "Try again");
      b.type = "button";
      b.addEventListener("click", () => opts.onRetry());
      foot.appendChild(b);
      root.appendChild(foot);
    }
    return root;
  }

  function verdictKey(label) {
    const k = String(label || "").toLowerCase().replace(/\s+/g, "-");
    return k === "no-verdict" || k === "inconclusive" || k === "can't-verify" ? "no-verdict" : k;
  }

  // A claim states a value; a lookup only names a measure (and maybe a year).
  // A figure other than a year, a yes/no question or a sentence is a claim to
  // check; a short measure ("unemployment texas 2023") or a what/how question
  // is a figure to find.
  const VERB = /\b(did|didn['\u2019]?t|does|doesn['\u2019]?t|do|don['\u2019]?t|is|isn['\u2019]t|was|wasn['\u2019]t|are|aren['\u2019]t|were|weren['\u2019]t|has|hasn['\u2019]t|have|had|will|won['\u2019]t|can|can['\u2019]t|cause[sd]?|won|lost|rose|fell|grew|recalled|banned|approved|signed|passed)\b/i;
  function intentOf(text) {
    const s = String(text || "").replace(/\s+/g, " ").trim();
    const t = s.replace(/\b(19|20)\d{2}\b/g, " ").replace(/\bq[1-4]\b/gi, " ");
    if (/\d/.test(t)) return "check";
    if (/^(what|how|which|when|where|who|whats|what['\u2019]s)\b/i.test(s)) return "find";
    if (/\?$/.test(s) || VERB.test(s)) return "check";
    return s.split(" ").length >= 8 ? "check" : "find";
  }

  // Real claims, each answered from an agency's own data (no AI search).
  const EXAMPLES = [
    "The economy added 200,000 jobs in November 2026",
    "Gasoline prices fell 8.6 percent in November 2026",
    "The Senate passed the One Big Beautiful Bill 51-50",
  ];

  // A lone web address: the page it names is fetched and checked.
  function isLink(text) {
    const s = String(text || "").trim();
    return /^https?:\/\/\S+$/i.test(s) && !!safeUrl(s);
  }

  global.MiradorView = { css: CSS, render, renderPassage, renderLookup, loading, error, safeUrl, copyText,
    verdictKey, intentOf, isLink, personal, examples: EXAMPLES };
})(typeof window !== "undefined" ? window : this);
