"""Approved Sukhumvit CRM v2 design reproduced in a Streamlit component."""
from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

try:  # Supports both `streamlit run app.py` and package-level validation.
    from .data_loader import load_sukhumvit_snapshot, load_published_snapshot
    from .monitoring import collect_monitoring
    from .reference_renderer import build_reference_html
except ImportError:  # pragma: no cover - Streamlit executes app.py as a script.
    from data_loader import load_sukhumvit_snapshot, load_published_snapshot
    from monitoring import collect_monitoring
    from reference_renderer import build_reference_html


st.set_page_config(page_title="Wellness Pet Hospital · Sukhumvit CRM v3", page_icon="W", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""<style>
  [data-testid="stHeader"], [data-testid="stToolbar"], #MainMenu, footer {display:none!important}
  .block-container {padding:0!important; max-width:none!important;} .stApp {background:#F5F3FF;}
  iframe {border:0!important; width:100%!important;}
</style>""", unsafe_allow_html=True)


def render_dashboard() -> str:
    profiles, segments = load_sukhumvit_snapshot()
    # Health is assessed on this actual dashboard refresh. No historical metric
    # is substituted when a monitoring baseline or matured labels are absent.
    return build_reference_html(profiles, segments, collect_monitoring(profiles))


try:
    profiles, segments, manifest = load_published_snapshot()
    with st.container():
        st.caption(f"Verified snapshot · As of {manifest['as_of_date']} · {manifest['counts']['dashboard_pets']:,} Pets · {manifest['run_id']}")
        if st.button("Refresh dashboard", key="refresh_snapshot"):
            st.rerun()
    if profiles.empty:
        st.info("This verified snapshot has no eligible Pets for the selected branch. Review eligibility and branch exclusions in the CRM DAG logs.")
        st.stop()
    components.html(render_dashboard(), height=3400, scrolling=True)
except (FileNotFoundError, ValueError) as error:
    st.error(f"Dashboard cannot load its validated source data: {error}")
    st.stop()
