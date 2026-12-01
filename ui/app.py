"""Streamlit User Interface for Document RAG - College Policy Intelligence."""

import sys
from pathlib import Path

# Ensure project root is in sys.path and remove 'ui' directory from sys.path
# to prevent 'ui/app.py' from shadowing the top-level 'app/' package.
_project_root = str(Path(__file__).resolve().parent.parent)
_ui_dir = str(Path(__file__).resolve().parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)
while _ui_dir in sys.path:
    sys.path.remove(_ui_dir)

import os
import requests
import streamlit as st

from ui.client import (
    BackendAPIClient,
    AuthenticationError,
    BackendConnectionError,
    APIValidationError,
    RateLimitError,
    ServiceUnavailableError,
    GatewayTimeoutError,
    APIClientError,
    format_conflict_markdown,
    format_citation_header,
    discover_evaluation_reports,
    read_evaluation_report_content,
    get_matching_json_export,
    get_database_document_summary,
    inspect_pdf_bytes,
)


def _resolve_default_backend_url() -> str:
    """Resolve the active FastAPI backend URL from env, live local ports, or .env."""
    env_url = os.getenv("BACKEND_API_URL")
    if env_url:
        return env_url.rstrip("/")

    for candidate in ("http://127.0.0.1:8080", "http://127.0.0.1:8005", "http://127.0.0.1:8000"):
        try:
            resp = requests.get(f"{candidate}/health", timeout=0.35)
            if resp.status_code == 200:
                return candidate
        except Exception:
            continue

    env_path = Path(_project_root) / ".env"
    if env_path.exists():
        try:
            for line in env_path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith("BACKEND_API_URL="):
                    val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        return val.rstrip("/")
        except Exception:
            pass

    return "http://127.0.0.1:8080"

# Page configuration
st.set_page_config(
    page_title="College Policy Intelligence - Document RAG",
    page_icon="🏛️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Institutional & Synthetic Dataset Disclaimer (Prominent Banner)
st.markdown(
    """
    > ⚠️ **Institutional & Synthetic Corpus Notice**: This assistant generates responses strictly based on ingested documents
    > and is **not an official or legally binding source of institutional decisions**. All underlying college policy documents
    > (e.g. Kestrel Valley Institute of Technology / KVIT) are **synthetic demonstration data** created for benchmarking and portfolio evaluation.
    """
)

# Sidebar Configuration
st.sidebar.title("🏛️ Document RAG")
st.sidebar.subheader("System Configuration")

default_api_base_url = _resolve_default_backend_url()
api_base_url = st.sidebar.text_input(
    "Backend API Base URL",
    value=default_api_base_url,
    help="Target FastAPI service address (e.g., http://127.0.0.1:8080)",
)

# Server health & cold-start status check
backend_online = False
try:
    health_resp = requests.get(f"{api_base_url.rstrip('/')}/health", timeout=1.5)
    if health_resp.status_code == 200:
        backend_online = True
        st.sidebar.success("● Backend Connected (Online)")
    else:
        st.sidebar.warning(f"⚠️ Backend status {health_resp.status_code}")
except Exception:
    is_local = "127.0.0.1" in api_base_url or "localhost" in api_base_url
    if is_local:
        st.sidebar.error(
            f"🔌 **Backend Not Reachable** at `{api_base_url}`.\n\n"
            "Start FastAPI in another terminal:\n"
            "`python -m uvicorn app.main:app --host 127.0.0.1 --port 8080 --reload`"
        )
    else:
        st.sidebar.info("⏳ **Waking Backend Server...** Free cloud instances sleep after inactivity. Please allow 15–30s on first load.")

st.sidebar.markdown("---")
st.sidebar.subheader("User Identity & Access")

if st.session_state.get("auth_token"):
    auth_user = st.session_state.get("auth_username", "user")
    selected_role = st.session_state.get("auth_role", "student")
    st.sidebar.success(f"🔓 Signed in as **`{auth_user}`** (`{selected_role.upper()}`)")
    if st.sidebar.button("Sign Out", use_container_width=True):
        st.session_state.pop("auth_token", None)
        st.session_state.pop("auth_role", None)
        st.session_state.pop("auth_username", None)
        st.rerun()
else:
    selected_role = st.sidebar.selectbox(
        "Simulated Access Role",
        options=["student", "faculty", "admin"],
        index=0,
        help="Governs SQL-level document filtering based on document allowed_roles",
    )
    with st.sidebar.form("streamlit_login_form"):
        login_user = st.text_input("Username", placeholder="student / faculty / admin")
        login_pass = st.text_input("Password", type="password")
        login_submit = st.form_submit_button("Sign In", use_container_width=True)
    if login_submit:
        if not login_user or not login_pass:
            st.sidebar.warning("Enter both username and password.")
        else:
            try:
                auth_data = BackendAPIClient(base_url=api_base_url).login(login_user.strip(), login_pass)
                st.session_state["auth_token"] = auth_data["access_token"]
                st.session_state["auth_role"] = auth_data["role"]
                st.session_state["auth_username"] = auth_data["username"]
                st.rerun()
            except APIClientError as exc:
                st.sidebar.error(f"Login failed: {exc}")

st.sidebar.caption(
    "🔒 **JWT Authentication**: Queries to `/ask` require a signed JWT Bearer token issued via `/auth/login`. "
    "The user role is derived strictly from the verified token."
)

st.sidebar.markdown("---")
st.sidebar.subheader("Retrieval & Reasoning Parameters")

top_k = st.sidebar.slider("Initial Candidates Depth (top_k)", min_value=5, max_value=50, value=20, step=5)
top_n = st.sidebar.slider("Final Passages Depth (top_n)", min_value=1, max_value=10, value=5, step=1)
version_aware = st.sidebar.checkbox("Enable Version-Aware Reasoning", value=True, help="Detects superseded documents and prioritizes current policy")
include_diagnostics = st.sidebar.checkbox("Show Retrieval Diagnostics", value=False, help="Displays latency breakdown and candidate counts (off by default)")

if st.sidebar.button("🧹 Clear Conversation History", use_container_width=True):
    st.session_state.messages = []
    st.rerun()

# Initialize session state for messages
if "messages" not in st.session_state:
    st.session_state.messages = []

# Main Area: Tabs
tab_assistant, tab_diff, tab_eval, tab_docs = st.tabs([
    "💬 Policy Assistant",
    "🔄 Compare Versions",
    "📊 Evaluation Benchmarks",
    "📑 Document Repository",
])


# ============================================================================
# TAB 1: POLICY ASSISTANT
# ============================================================================
with tab_assistant:
    st.header("College Policy & Document Assistant")
    st.markdown(
        f"Ask questions about course syllabi, grading criteria, administrative policies, or compliance guidelines. "
        f"Currently browsing as **`{selected_role.upper()}`**."
    )

    # Render previous conversation history
    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            if msg["role"] == "user":
                st.markdown(msg["content"])
            else:
                # Assistant message rendering
                if msg.get("has_policy_conflict"):
                    st.warning("⚠️ **Policy Version Conflict Detected**: Evidence contains both active and superseded policies.")
                    if msg.get("conflict_details"):
                        for conf in msg["conflict_details"]:
                            st.info(format_conflict_markdown(conf))

                if msg.get("abstained"):
                    st.info(
                        "ℹ️ **No Sufficient Evidence Found**: The system searched available authorized documents for your role, "
                        "but could not find sufficient verifiable evidence to answer this question. (Abstained to prevent hallucination)."
                    )
                    if msg.get("content"):
                        st.caption(f"System statement: *{msg['content']}*")
                else:
                    st.markdown(msg["content"])

                    # Citations Accordion
                    citations = msg.get("citations", [])
                    if citations:
                        with st.expander(f"📚 Verified Citations ({len(citations)})", expanded=False):
                            for c in citations:
                                st.markdown(format_citation_header(c))
                                if c.get("snippet"):
                                    st.caption(f'"{c["snippet"]}"')

                # Diagnostics Accordion
                diagnostics = msg.get("diagnostics")
                if diagnostics and include_diagnostics:
                    with st.expander("🔬 Retrieval Diagnostics (Role-Filtered)", expanded=False):
                        timings = diagnostics.get("timings_ms", {})
                        col1, col2, col3, col4, col5 = st.columns(5)
                        col1.metric("Vector Matches", diagnostics.get("vector_count", 0))
                        col2.metric("Keyword Matches", diagnostics.get("keyword_count", 0))
                        col3.metric("Fused Candidates", diagnostics.get("fused_count", 0))
                        col4.metric("Final Passages", diagnostics.get("reranked_count", 0))
                        col5.metric("Total Latency", f"{timings.get('total_retrieval_ms', 0):.1f} ms")

                        st.markdown("**Stage Timings**:")
                        st.text(
                            f"  - Dense Vector Search:  {timings.get('vector_search_ms', 0):.2f} ms\n"
                            f"  - Sparse Keyword Search: {timings.get('keyword_search_ms', 0):.2f} ms\n"
                            f"  - Reciprocal Rank Fusion: {timings.get('rrf_fusion_ms', 0):.2f} ms\n"
                            f"  - Cross-Encoder Rerank:  {timings.get('reranking_ms', 0):.2f} ms"
                        )
                        st.caption("🔒 Security Note: Diagnostics counts reflect only documents authorized for your active role.")

    # User Input
    user_query = st.chat_input("Ask a question about college policies, grading, remote work, or academic integrity...")
    if user_query:
        # Display user turn
        st.session_state.messages.append({"role": "user", "content": user_query})
        with st.chat_message("user"):
            st.markdown(user_query)

        # Call Backend Client
        client = BackendAPIClient(
            base_url=api_base_url,
            auth_token=st.session_state.get("auth_token"),
        )
        with st.chat_message("assistant"):
            with st.spinner("Searching authorized policies and generating answer..."):
                try:
                    response = client.ask(
                        question=user_query,
                        role=selected_role,
                        top_k=top_k,
                        top_n=top_n,
                        version_aware=version_aware,
                        include_diagnostics=include_diagnostics,
                    )

                    # Extract response data
                    msg_data = {
                        "role": "assistant",
                        "content": response.answer,
                        "abstained": response.abstained,
                        "has_policy_conflict": response.has_policy_conflict,
                        "conflict_details": [c.model_dump() for c in (response.conflict_details or [])],
                        "citations": [c.model_dump() for c in response.citations],
                        "diagnostics": response.diagnostics.model_dump() if response.diagnostics else None,
                    }
                    st.session_state.messages.append(msg_data)

                    # Render response
                    if response.has_policy_conflict:
                        st.warning("⚠️ **Policy Version Conflict Detected**: Evidence contains both active and superseded policies.")
                        if response.conflict_details:
                            for conf in response.conflict_details:
                                st.info(format_conflict_markdown(conf))

                    if response.abstained:
                        st.info(
                            "ℹ️ **No Sufficient Evidence Found**: The system searched available authorized documents for your role, "
                            "but could not find sufficient verifiable evidence to answer this question. (Abstained to prevent hallucination)."
                        )
                        if response.answer:
                            st.caption(f"System statement: *{response.answer}*")
                    else:
                        st.markdown(response.answer)

                        if response.citations:
                            with st.expander(f"📚 Verified Citations ({len(response.citations)})", expanded=True):
                                for c in response.citations:
                                    st.markdown(format_citation_header(c))
                                    if c.snippet:
                                        st.caption(f'"{c.snippet}"')

                    if response.diagnostics and include_diagnostics:
                        with st.expander("🔬 Retrieval Diagnostics (Role-Filtered)", expanded=False):
                            diag = response.diagnostics
                            col1, col2, col3, col4, col5 = st.columns(5)
                            col1.metric("Vector Matches", diag.vector_count)
                            col2.metric("Keyword Matches", diag.keyword_count)
                            col3.metric("Fused Candidates", diag.fused_count)
                            col4.metric("Final Passages", diag.reranked_count)
                            col5.metric("Total Latency", f"{diag.timings_ms.get('total_retrieval_ms', 0):.1f} ms")

                            st.markdown("**Stage Timings**:")
                            st.text(
                                f"  - Dense Vector Search:  {diag.timings_ms.get('vector_search_ms', 0):.2f} ms\n"
                                f"  - Sparse Keyword Search: {diag.timings_ms.get('keyword_search_ms', 0):.2f} ms\n"
                                f"  - Reciprocal Rank Fusion: {diag.timings_ms.get('rrf_fusion_ms', 0):.2f} ms\n"
                                f"  - Cross-Encoder Rerank:  {diag.timings_ms.get('reranking_ms', 0):.2f} ms"
                            )
                            st.caption("🔒 Security Note: Diagnostics counts reflect only documents authorized for your active role.")

                except AuthenticationError as exc:
                    st.error(f"🔐 **Authentication Required**: {exc} Sign in using the sidebar first.")
                except BackendConnectionError as exc:
                    st.error(f"🔌 **Backend Connection Error**: {exc}")
                except APIValidationError as exc:
                    st.error(f"❌ **Validation Error**: {exc}")
                except RateLimitError as exc:
                    st.warning(f"⏳ **Rate Limit Exceeded**: {exc}")
                except ServiceUnavailableError as exc:
                    st.error(f"⚠️ **Service Unavailable**: {exc}")
                except GatewayTimeoutError as exc:
                    st.error(f"⏱️ **Gateway Timeout**: {exc}")
                except APIClientError as exc:
                    st.error(f"🚨 **API Error**: {exc}")
                except Exception as exc:
                    st.error(f"🚨 **Unexpected Application Error**: {exc}")


# ============================================================================
# TAB 2: POLICY CHANGE INTELLIGENCE & DIFF (PHASE 7)
# ============================================================================
with tab_diff:
    st.header("Policy Change Intelligence & Clause-Level Diff")
    st.markdown(
        "Compare policy versions deterministically across lineage DAGs. "
        "View old values struck through (~~old~~) and new values highlighted (**new**) with verified source citations."
    )

    lineage_options = {
        "Attendance and Leave Policy (2023 vs 2025)": "attendance",
        "Examination and Assessment Rules (2023 vs 2025 Circular)": "exam",
        "Hostel Rules (2024 vs 2025)": "hostel",
    }

    col_sel, col_date = st.columns([2, 1])
    with col_sel:
        selected_lineage_label = st.selectbox("Select Policy Lineage to Compare", options=list(lineage_options.keys()))
        selected_lineage_id = lineage_options[selected_lineage_label]
    with col_date:
        as_of_input = st.date_input("As-of Historical Date (Optional)", value=None)

    if st.button("🔍 Compare Versions", type="primary", use_container_width=True):
        try:
            from app.core.database import SessionLocal
            from app.services.clause_diff import ClauseDiffService

            with SessionLocal() as db:
                diff_svc = ClauseDiffService(db)
                lineage_rec = diff_svc.get_lineage_by_identifier(selected_lineage_id)
                if not lineage_rec:
                    st.error(f"Policy lineage '{selected_lineage_id}' not found.")
                else:
                    diff_res = diff_svc.diff_lineage(lineage_rec)

                    st.success(f"**{diff_res.summary}**")
                    m1, m2, m3 = st.columns(3)
                    m1.metric("Changed Metrics / Clauses", diff_res.total_changes)
                    m2.metric("Unchanged Invariable Clauses", diff_res.total_unchanged)
                    m3.metric("Newly Added Provisions", diff_res.total_added)

                    st.markdown("### 📋 ChangeCards: Old vs. New Comparison")
                    for card in diff_res.change_cards:
                        with st.container():
                            st.markdown(f"#### 📌 {card.topic} `({card.scope.upper()})`")
                            c1, c2 = st.columns(2)
                            with c1:
                                st.error(
                                    f"**Previous Rule:** ~~{card.old.value}~~\n\n"
                                    f"*Source: {card.old.source} (Page {card.old.page})*"
                                )
                            with c2:
                                st.success(
                                    f"**Active Amended Rule:** **{card.new.value}**\n\n"
                                    f"*Source: {card.new.source} (Page {card.new.page})*"
                                )
                            st.markdown("---")

                    with st.expander("🔎 View All Clause-Level Deltas & Statuses"):
                        for delta in diff_res.clause_deltas:
                            status_badge = (
                                "🟢 CHANGED"
                                if delta.status == "changed"
                                else ("🔵 ADDED" if delta.status == "added" else "⚪ UNCHANGED")
                            )
                            st.markdown(f"**{delta.clause_ref or 'General'} - {delta.topic}** [{status_badge}]")
                            if delta.old_value and delta.new_value:
                                st.markdown(f"- Previous: ~~{delta.old_value}~~ | Current: **{delta.new_value}**")
                            elif delta.new_value:
                                st.markdown(f"- Added: **{delta.new_value}**")
                            st.caption(
                                f"Predecessor: {delta.old_source or 'N/A'} | Successor: {delta.new_source or 'N/A'}"
                            )
                            st.markdown("")
        except Exception as exc:
            st.error(f"Error computing version diff: {exc}")


# ============================================================================
# TAB 3: EVALUATION BENCHMARKS
# ============================================================================
with tab_eval:
    st.header("Evaluation Benchmarks & Diagnostics")
    st.markdown(
        "Inspect real evaluation results and comparative benchmarks generated from `eval/results/`. "
        "Benchmarks compare vector-only, keyword-only, hybrid, hybrid-plus-reranking, and version-aware pipelines."
    )

    results_dir = Path("eval/results")
    reports = discover_evaluation_reports(results_dir)

    if not reports:
        st.info("No benchmark reports found in `eval/results/`. Run the evaluation CLI to generate reports:")
        st.code("python -m eval.run_eval --golden-path eval/kvit_golden.jsonl", language="bash")
    else:
        selected_report_name = st.selectbox(
            "Select Benchmark Run",
            options=[r.name for r in reports],
            index=0,
        )

        if selected_report_name:
            report_path = results_dir / selected_report_name
            try:
                report_content = read_evaluation_report_content(report_path)
                st.markdown(report_content)
            except Exception as exc:
                st.error(f"Failed to read report {selected_report_name}: {exc}")

            json_export = get_matching_json_export(report_path)
            if json_export:
                json_name, json_data, is_valid = json_export
                if is_valid:
                    st.download_button(
                        label="📥 Download Raw JSON Results",
                        data=json_data,
                        file_name=json_name,
                        mime="application/json",
                    )
                else:
                    st.warning(f"⚠️ Matching export `{json_name}` is present but contains malformed JSON.")


# ============================================================================
# TAB 3: DOCUMENT REPOSITORY (READ-ONLY)
# ============================================================================
with tab_docs:
    st.header("Institutional Document Repository")
    st.markdown(
        "Inspect policy documents and chunks currently stored in the database. "
        "Access is governed by institutional Role-Based Access Control (RBAC) and version lineage."
    )

    try:
        from app.core.database import SessionLocal
        with SessionLocal() as db:
            summary = get_database_document_summary(db)

            col1, col2, col3 = st.columns(3)
            col1.metric("Indexed Documents", summary["total_docs"])
            col2.metric("Total Extracted Chunks", summary["total_chunks"])
            col3.metric("Total Document Pages", summary["total_pages"])

            st.dataframe(summary["rows"], use_container_width=True)

    except Exception as exc:
        st.warning(f"Could not load live document records from database: {exc}")

    st.markdown("---")
    st.subheader("📄 Policy PDF Inspection & Preview (Read-Only)")
    st.caption("Upload a policy PDF to inspect its page count and structure prior to formal ingestion.")

    uploaded_pdf = st.file_uploader("Select PDF file to inspect", type=["pdf"], key="pdf_preview_uploader")
    if uploaded_pdf is not None:
        try:
            pdf_info = inspect_pdf_bytes(uploaded_pdf.getvalue(), uploaded_pdf.name)

            pcol1, pcol2 = st.columns(2)
            pcol1.metric("File Name", pdf_info["filename"])
            pcol2.metric("Parsed Pages", f"{pdf_info['num_pages']} pages ({pdf_info['file_size_kb']:.1f} KB)")

            if pdf_info["num_pages"] > 0 and pdf_info["preview_text"]:
                with st.expander("🔍 Page 1 Text Preview", expanded=True):
                    preview_excerpt = pdf_info["preview_text"][:500] + ("..." if len(pdf_info["preview_text"]) > 500 else "")
                    st.text(preview_excerpt)

            st.info(
                "🔒 **Read-Only Inspection Notice**: Direct database ingestion from the UI is disabled for institutional data integrity. "
                "To ingest new institutional policies, register them in `docs/documents_manifest.csv` and run the verified CLI pipeline: "
                "`python -m app.cli.ingest`."
            )
        except Exception as exc:
            st.error(f"Failed to parse PDF file: {exc}")


