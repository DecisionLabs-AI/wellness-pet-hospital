"""Render the approved HTML master with validated Sukhumvit data only."""
from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path
from typing import Any

import pandas as pd

try:  # Supports both `streamlit run app.py` and package-level validation.
    from .data_loader import BRANCH_NAME, RISK_THRESHOLD, VALUE_THRESHOLD
except ImportError:  # pragma: no cover - Streamlit executes app.py as a script.
    from data_loader import BRANCH_NAME, RISK_THRESHOLD, VALUE_THRESHOLD


MASTER = Path(__file__).with_name("approved_html_master.html")


def _value(value: object) -> str:
    return "Not available" if value is None or pd.isna(value) or str(value).strip() in {"", "nan"} else str(value)


def _action(priority: str) -> str:
    return {
        "P1": "Manual review first — check consent and appropriate follow-up.",
        "P2": "Selective manual review — check consent and appropriate follow-up.",
        "P3": "Protect / monitor through routine human review.",
        "P4": "Routine CRM monitoring only; no automated outreach.",
    }[priority]


def _pets_json(profiles: pd.DataFrame) -> str:
    rows: list[dict[str, object]] = []
    for item in profiles.itertuples(index=False):
        threshold = float(item.personalized_threshold_days)
        median_gap = float(item.median_visit_gap_days)
        recent = _value(item.most_recent_three_gaps_days)
        rows.append({
            "pet_id": item.anonymous_pet_id,
            "owner_name": "Not available",
            "pet_name": "Not available",
            "risk_probability": float(item.predicted_personalized_nonreturn_risk),
            "historical_value": float(item.total_historical_revenue),
            "last_visit": _value(item.last_qualifying_visit_date),
            "recency_days": int(item.days_since_last_visit_at_anchor),
            "personalized_threshold": f"{threshold:.1f} days",
            "visit_gap": f"Median {median_gap:.1f} days · recent: {recent}",
            "service_history": escape(_value(item.service_history_latest_5_catalog_items_asof_anchor)),
            "recommended_action": _action(item.priority_group),
            "contact_status": "Need Attention",
            "next_action": "Not available — choose after manual review",
            "crm_note": "",
        })
    return json.dumps(rows, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _segments_json(segments: pd.DataFrame) -> str:
    labels = {
        "P1": "P1 · Review First", "P2": "P2 · Selective Review",
        "P3": "P3 · Protect / Monitor", "P4": "P4 · Monitor",
    }
    colors = {"P1": "bg-rose-400", "P2": "bg-amber-400", "P3": "bg-purple-500", "P4": "bg-slate-400"}
    total = int(segments.pets.sum())
    values = {"ALL": {"label": "All Priority Groups", "pets": total,
                       "histValue": float(segments.historical_value.sum()), "sharePct": "100.0%", "barColor": "bg-violetcrm",
                       "insightTitle": "Portfolio Management Insight",
                       "insightText": "Select a priority group to review its Pets, observed Historical Value and appropriate CRM review focus."}}
    for item in segments.itertuples(index=False):
        values[item.priority_group] = {
            "label": labels[item.priority_group], "pets": int(item.pets), "histValue": float(item.historical_value),
            "sharePct": f"{100 * item.pets / total:.1f}%", "barColor": colors[item.priority_group],
            "insightTitle": labels[item.priority_group],
            "insightText": {
                "P1": "High behavioral risk and high observed Historical Value: manual review first.",
                "P2": "High behavioral risk with lower Historical Value: consider selective review according to capacity.",
                "P3": "High observed Historical Value with lower behavioral risk: protect the ongoing relationship.",
                "P4": "Lower behavioral risk and lower Historical Value: retain in routine monitoring.",
            }[item.priority_group],
        }
    return json.dumps(values, ensure_ascii=False)


def _status_class(status: str) -> str:
    if status == "Checked — Passed":
        return "bg-emerald-50 border-emerald-200 text-emerald-700"
    if "Review Suggested" in status:
        return "bg-amber-50 border-amber-200 text-amber-700"
    return "bg-lavender-pill border-lavender-card text-violetcrm"


def build_model_health(health: dict[str, dict[str, Any]]) -> str:
    """Render monitoring results without converting missing evidence into claims."""
    data_quality = health["data_quality"]
    drift = health["drift"]
    performance = health["performance"]
    cards = [
        ("Data Quality · Every refresh", data_quality),
        ("Data & Prediction Drift · Monthly", drift),
        ("Model Performance Review · Every 3 months", performance),
    ]
    card_html = "".join(
        f'''<div class="rounded-xl border border-lavender-card bg-lavender-subtle p-3.5">
          <div class="text-[11px] font-bold text-plum-secondary">{escape(title)}</div>
          <span class="mt-1.5 inline-flex rounded-full border px-2 py-0.5 text-[11px] font-extrabold {_status_class(item['status'])}">{escape(item['status'])}</span>
          <div class="mt-2 text-[11px] leading-relaxed text-plum-muted">{escape(item['details'])}</div>
          <div class="mt-2 border-t border-lavender-card pt-2 text-[10.5px] text-plum-secondary"><strong>Last Checked:</strong> {escape(item['checked_at'])}<br><strong>Next Review Due:</strong> {escape(item['next_review_due'])}</div>
        </div>'''
        for title, item in cards
    )
    policy = health["policy"]
    return f'''<section class="rounded-2xl border border-lavender-card bg-white p-5 crm-shadow space-y-4">
      <div class="flex items-start justify-between gap-3">
        <div><h3 class="text-sm font-bold text-plum">Model Health</h3><p class="text-xs text-plum-muted mt-0.5">Monitoring is separate from CRM priority decisions and uses evidence available at review time.</p></div>
        <span class="inline-flex rounded-full bg-lavender-pill border border-lavender-card px-2.5 py-1 text-[11px] font-bold text-violetcrm">Evidence-aware monitoring</span>
      </div>
      <div class="grid grid-cols-1 md:grid-cols-3 gap-3">{card_html}</div>
      <div class="rounded-xl border border-lavender-card bg-lavender-subtle p-3 text-xs leading-relaxed text-plum-secondary"><strong class="text-plum">Monitoring Policy:</strong> {escape(policy['text'])}<br><strong class="text-plum">Drift response:</strong> {escape(policy['drift_action'])}</div>
      <details class="rounded-xl border border-lavender-card bg-white px-3.5 py-2.5 text-xs text-plum-secondary"><summary class="cursor-pointer font-bold text-violetcrm">Monitoring Details</summary><div class="pt-3 space-y-1.5 leading-relaxed"><div><strong class="text-plum">Data Quality scope:</strong> dashboard input schema, required-field missingness, duplicate anonymous Pet IDs and parseable dashboard dates at each actual refresh.</div><div><strong class="text-plum">Baseline requirement:</strong> a verified reference population plus a later, distinct comparable snapshot with the same feature definitions.</div><div><strong class="text-plum">PSI (provisional):</strong> {escape(drift['policy'])}</div><div><strong class="text-plum">Drift features:</strong> {escape(policy['drift_features'])}.</div><div><strong class="text-plum">Performance:</strong> calculate Precision, Recall, F1 and PR-AUC only using fully matured outcome labels. Historical held-out results are not presented as current performance.</div></div></details>
    </section>'''


OVERRIDE_SCRIPT = """
  <script>
    // v3 keeps the master layout but groups detailed CRM states into three employee workflow columns.
    function renderOps() {
      const list = getFilteredSortedPets();
      const pane = document.getElementById("workspace-pane");
      document.getElementById("result-counter").textContent = `${list.length} Pet${list.length === 1 ? '' : 's'} shown`;
      if (!list.some(item => item.pet_id === selectedPetId)) selectedPetId = list.length ? list[0].pet_id : null;
      if (currentView === "kanban") {
        const columns = [
          {name:"Not Started", sub:"Need Attention", states:["Need Attention"], tint:"bg-lavender-subtle"},
          {name:"In Progress", sub:"Contacted · Follow-up · No Answer", states:["Contacted","Follow-up","No Answer"], tint:"bg-amber-50"},
          {name:"Completed", sub:"Booked · Closed", states:["Booked","Closed"], tint:"bg-emerald-50"}
        ];
        pane.innerHTML = `<div class="grid grid-cols-1 md:grid-cols-3 gap-3">${columns.map(column => {
          const cards = list.filter(item => column.states.includes(item.contact_status));
          return `<div class="rounded-2xl border border-lavender-card ${column.tint} p-3.5 min-h-[330px]"><div class="flex items-start justify-between gap-2 mb-3 border-b border-lavender-card pb-2.5"><div><div class="text-sm font-extrabold text-plum">${column.name}</div><div class="text-[10.5px] text-plum-muted">${column.sub}</div></div><span class="rounded-full bg-white border border-lavender-border px-2 py-0.5 text-[11px] font-bold text-violetcrm">${cards.length}</span></div><div class="space-y-2.5">${cards.length ? cards.map(item => { const selected = item.pet_id === selectedPetId ? 'ring-2 ring-violetcrm' : ''; return `<button type="button" onclick="selectPet('${item.pet_id}')" class="block w-full text-left rounded-xl bg-white border border-lavender-card p-3 crm-shadow hover:border-violetcrm transition ${selected}"><div class="flex justify-between gap-2"><div><div class="text-xs font-extrabold text-plum">${item.pet_id}</div><div class="text-[10.5px] text-plum-muted mt-0.5">Pet / owner: Not available</div></div>${priorityBadgeHtml(item.priority)}</div><div class="grid grid-cols-2 gap-2 mt-2.5 text-[11px]"><div><div class="text-plum-muted">Risk</div><div class="font-extrabold text-plum">${(item.risk_probability*100).toFixed(1)}%</div></div><div><div class="text-plum-muted">Hist. Value</div><div class="font-extrabold text-plum">฿${item.historical_value.toLocaleString()}</div></div></div><div class="mt-2 flex justify-between gap-2 text-[10.5px]"><span class="rounded-full bg-lavender-pill text-violetcrm px-2 py-0.5 font-bold">${item.contact_status}</span><span class="text-plum-muted">${item.recency_days}d recency</span></div><button type="button" onclick="event.stopPropagation(); openFullDetail('${item.pet_id}')" class="mt-2 w-full rounded-lg bg-lavender-subtle hover:bg-lavender-pill border border-lavender-border py-1 text-[10.5px] font-bold text-violetcrm">Open Detail Page →</button></button>`; }).join('') : '<div class="py-9 text-center text-xs text-plum-muted">No Pets in this workflow group.</div>'}</div></div>`;
        }).join('')}</div>`;
      } else {
        pane.innerHTML = `<div class="rounded-2xl bg-white border border-lavender-card overflow-hidden crm-shadow"><div class="overflow-x-auto"><table class="w-full text-left border-collapse text-xs"><thead><tr class="bg-lavender-subtle border-b border-lavender-card text-plum-secondary font-bold"><th class="py-3 px-3.5">Pet ID</th><th class="py-3 px-3">Risk Prob</th><th class="py-3 px-3">Hist. Value</th><th class="py-3 px-3">Priority</th><th class="py-3 px-3">Contact Status</th><th class="py-3 px-3.5">Detail</th></tr></thead><tbody class="divide-y divide-lavender-card">${list.map(item => `<tr onclick="selectPet('${item.pet_id}')" class="cursor-pointer transition ${item.pet_id === selectedPetId ? 'bg-lavender-pill/60' : 'hover:bg-lavender-subtle'}"><td class="py-2.5 px-3.5 font-bold text-plum">${item.pet_id}</td><td class="py-2.5 px-3 font-semibold text-plum">${(item.risk_probability*100).toFixed(1)}%</td><td class="py-2.5 px-3 font-semibold text-plum">฿${item.historical_value.toLocaleString()}</td><td class="py-2.5 px-3">${priorityBadgeHtml(item.priority)}</td><td class="py-2.5 px-3"><span class="inline-flex rounded-full bg-lavender-pill text-violetcrm px-2.5 py-0.5 text-[11px] font-semibold">${item.contact_status}</span></td><td class="py-2.5 px-3.5"><button type="button" onclick="event.stopPropagation(); openFullDetail('${item.pet_id}')" class="rounded-lg bg-violetcrm text-white px-2.5 py-1 text-[11px] font-bold">View Detail</button></td></tr>`).join('')}</tbody></table></div></div>`;
      }
      renderDetailPanel(); renderFullDetailView();
    }
    renderOps(); renderPortfolioExplorer();
  </script>
"""


def build_reference_html(
    profiles: pd.DataFrame,
    segments: pd.DataFrame,
    health: dict[str, dict[str, Any]] | None = None,
) -> str:
    if not MASTER.is_file():
        raise FileNotFoundError(f"Approved HTML master missing: {MASTER}")
    html = MASTER.read_text(encoding="utf-8")
    html, pets_matches = re.subn(r"const initialPets = \[.*?\n    \];", lambda _: f"const initialPets = {_pets_json(profiles)};", html, count=1, flags=re.S)
    html, segment_matches = re.subn(r"const PORTFOLIO_SEGMENTS = \{.*?\n    \};", lambda _: f"const PORTFOLIO_SEGMENTS = {_segments_json(segments)};", html, count=1, flags=re.S)
    if pets_matches != 1 or segment_matches != 1:
        raise ValueError("Dashboard template adapter no longer matches; refuse illustrative data")
    # The handover master contains illustrative cohort counts. Replace all of
    # them, including JavaScript ratios, before displaying a current snapshot.
    eligible_count = len(profiles)
    high_risk_count = int(profiles.is_high_risk.sum())
    p1_count = int(profiles.priority_group.eq("P1").sum())
    html = re.sub(r"\b310\b", str(eligible_count), html)
    html = re.sub(r"\b69\b(?!\.)", str(high_risk_count), html)
    html = html.replace('<span class="text-plum font-bold">16</span>', f'<span class="text-plum font-bold">{p1_count}</span>')
    html = html.replace('16 P1', f'{p1_count} P1').replace('<strong>16</strong> P1', f'<strong>{p1_count}</strong> P1')
    html = html.replace('<span class="text-violetcrm font-extrabold">16</span>', f'<span class="text-violetcrm font-extrabold">{p1_count}</span>')
    risk_pct = 100 * high_risk_count / max(1, eligible_count)
    p1_pct = 100 * p1_count / max(1, eligible_count)
    html = html.replace('style="width: 24%;"', f'style="width: {risk_pct:.1f}%;"').replace('22.3%', f'{risk_pct:.1f}%')
    html = html.replace('style="width: 11%;"', f'style="width: {p1_pct:.1f}%;"').replace('5.2%', f'{p1_pct:.1f}%')
    html = html.replace('Demo Session Preview', 'Verified CRM Snapshot').replace(
        'Interactive sample view illustrating layout, priority filter, Kanban &amp; List sync, and Pet Detail Panel.',
        'Published by the CRM DAG. Workflow changes are browser-session only; no messages are sent.')
    html = html.replace('let selectedPetId = "SKV-104";', f'let selectedPetId = "{profiles.iloc[0].anonymous_pet_id}";')
    html = html.replace('placeholder="e.g. SKV-104"', f'placeholder="e.g. {profiles.iloc[0].anonymous_pet_id}"')
    # Replace illustrative static management values with the actual, validated current snapshot.
    segment_map = segments.set_index("priority_group")
    for code in ["P1", "P2", "P3", "P4"]:
        source_patterns = {
            "P1": ("16 Pets · ฿286,997", "Cost per pet: ฿17,937"),
            "P2": ("53 Pets · ฿436,249", "Cost per pet: ฿8,231"),
            "P3": ("74 Pets · ฿1,654,140", "Cost per pet: ฿22,353"),
            "P4": ("167 Pets · ฿1,254,829", "Cost per pet: ฿7,514"),
        }
        row = segment_map.loc[code]
        old_count_value, old_avg = source_patterns[code]
        html = html.replace(old_count_value, f"{int(row.pets)} Pets · ฿{row.historical_value:,.0f}")
        html = html.replace(old_avg, f"Average Historical Value / Pet: ฿{row.average_historical_value:,.0f}")
    html = html.replace("Cost per pet:", "Average Historical Value / Pet:")
    html = html.replace("3632215", f"{segments.historical_value.sum():.0f}")
    html = html.replace("Cost per Pet", "Average Historical Value per Pet")
    if health is None:
        health = {
            "data_quality": {"status": "Not Checked", "checked_at": "Not Checked", "next_review_due": "Not Checked", "details": "No dashboard refresh validation was supplied."},
            "drift": {"status": "Not Assessed", "checked_at": "Not Checked", "next_review_due": "Not Checked", "details": "No verified comparable snapshots were supplied.", "policy": "PSI cannot be assessed without a verified baseline and later comparable snapshot."},
            "performance": {"status": "Awaiting Matured Labels", "checked_at": "Not Checked", "next_review_due": "Not Checked", "details": "No matured-label review was supplied."},
            "policy": {"text": "Data Quality every refresh → Drift monthly → Performance every 3 months.", "drift_action": "Drift alert triggers manual investigation, not automatic retraining.", "drift_features": "Not available"},
        }
    html = html.replace("<!-- Management Decision Card -->", build_model_health(health) + "\n        <!-- Management Decision Card -->")
    # Remove fabricated quick-action examples but preserve editable action workflow.
    html = html.replace(
        '"Call owner today for wellness check-in",\n        "Send LINE reminder with available morning slots",\n        "Book follow-up appointment at Sukhumvit branch",\n        "No answer — schedule second call tomorrow"',
        '"Review consent and contact eligibility",\n        "Review service history before manual decision",\n        "Set next action after manual review"',
    )
    html = html.replace("</body>", OVERRIDE_SCRIPT + "\n</body>")
    return html
