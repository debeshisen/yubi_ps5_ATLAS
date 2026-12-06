"""Run the read-only ATLAS dashboard with `streamlit run src/atlas/dashboard/app.py`."""
from __future__ import annotations

from pathlib import Path
import sys

# Support the documented source-checkout launch command without requiring an
# editable package installation.
_SRC = Path(__file__).resolve().parents[2]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import streamlit as st

from atlas.dashboard.data_access import DashboardDataAccess
from atlas.dashboard import page_views as views


PAGES = {
    "Executive Overview": views.overview,
    "Client Portfolios": views.clients,
    "Agent Activity": views.agent_activity,
    "Compliance Centre": views.compliance,
    "Execution Monitor": views.execution,
    "Risk Analytics": views.risk,
    "Backtesting": views.backtesting,
    "Audit Centre": views.audit,
    "Market Data & Readiness": views.readiness,
}


@st.cache_resource(show_spinner="Loading persisted ATLAS records…")
def _load_dashboard_data():
    return DashboardDataAccess().load()


def main() -> None:
    st.set_page_config(page_title="ATLAS | Portfolio Control Room", page_icon="◈", layout="wide",
                       initial_sidebar_state="expanded")
    st.markdown("""
    <style>
    .stApp { background: radial-gradient(ellipse at 5% 0%, #152a39 0%, #0b1218 44%, #0a1015 100%); }
    [data-testid="stSidebar"] { background: #101b24; border-right: 1px solid #263746; }
    .block-container { padding-top: 1.6rem; max-width: 1600px; }
[data-testid="stMetric"] { background: #13212c; border: 1px solid #294052; padding: 16px 18px; border-radius: 12px; min-height: 112px; }
[data-testid="stMetricLabel"] { white-space: normal !important; overflow: visible !important; text-overflow: clip !important; }
[data-testid="stMetricValue"] { white-space: normal !important; overflow-wrap: anywhere !important; font-size: clamp(1.1rem, 2vw, 1.8rem) !important; }
.stDataFrame { max-width: 100%; }
@media (max-width: 800px) { .block-container { padding-left: 1rem; padding-right: 1rem; } [data-testid="stMetric"] { padding: 10px 12px; } }
    .atlas-kicker { color:#65d7b8; letter-spacing:.14em; font-size:.75rem; font-weight:700; }
    </style>
    """, unsafe_allow_html=True)
    with st.sidebar:
        st.markdown("<div class='atlas-kicker'>ATLAS · CONTROL ROOM</div>", unsafe_allow_html=True)
        st.title("Portfolio intelligence")
        st.caption("Read-only · persisted evidence")
        selection = st.radio("Navigate", tuple(PAGES), label_visibility="collapsed")
        st.divider()
        st.caption("Historical data readiness")
        st.error("BLOCKED")
        st.caption("Synthetic scenarios are always labelled. This dashboard cannot place orders or change account state.")
        if st.button("Refresh persisted data", use_container_width=True):
            st.cache_data.clear()
            st.cache_resource.clear()
            st.rerun()

    st.markdown("<div class='atlas-kicker'>INDIAN MARKETS · PORTFOLIO SIMULATION</div>", unsafe_allow_html=True)
    st.title(selection)
    st.caption("ATLAS · Auditable proposal and simulation workspace")
    try:
        data = _load_dashboard_data()
    except Exception as exc:
        st.error(f"Dashboard data could not be loaded: {type(exc).__name__}: {exc}")
        st.info("Review the configured read-only data paths. The dashboard does not modify source records.")
        return
    st.session_state["atlas_dashboard_data_status"] = {
        "accounts": len(data.accounts), "runs": len(data.runs), "database_status": data.database_status,
        "run_status": data.run_status,
    }
    try:
        PAGES[selection](st, data)
    except Exception as exc:
        st.error(f"This page could not render its persisted data: {type(exc).__name__}: {exc}")
        st.caption("No backend state was changed. Inspect artifact integrity and schema compatibility.")


if __name__ == "__main__":
    main()
