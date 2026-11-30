"""Exercise the real field table and event handlers in Chromium, without external APIs."""

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright


@pytest.fixture
def page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        script = (Path(__file__).parents[1] / "src/schematerial/static/app.js").read_text(
            encoding="utf-8"
        )
        # Only suppress application startup; render and exercise the production DOM handlers.
        page.add_script_tag(content=script[: script.rindex("start().catch")])
        page.evaluate("""() => {
          state.info = {predicates: ['skos:closeMatch']};
          state.toOntology = false;
          const candidates = ['A', 'B', 'C'].map(id => ({
            object_id: 'target:' + id, object_label: id, score: 1,
            evidence: ['Evidence for ' + id], review: []
          }));
          state.fields = {target_fields: [{id: 'target:manual', code: 'Manual'}], rows: [{
            field: {id: 'source:field', code: 'field'}, mappings: [], candidates, ruled: []
          }]};
          window.sent = [];
          window.productionDecide = decide;
          decide = async (payload) => {
            sent.push(payload);
            const row = state.fields.rows[0];
            if (payload.decision === 'remove') {
              row.mappings = row.mappings.filter(m => m.object_id !== payload.object_id);
            } else {
              row.mappings = row.mappings.filter(m => m.object_id !== payload.object_id);
              row.mappings.push({...payload, predicate_id: payload.predicate,
                status: payload.decision === 'accept' ? 'accepted' : 'rejected'});
            }
            document.body.replaceChildren(fieldTable());
          };
          document.body.replaceChildren(fieldTable());
        }""")
        page.get_by_role("button", name="field", exact=True).click()
        yield page
        browser.close()


def test_rejecting_candidate_keeps_alternative_and_rejection(page):
    page.get_by_role("button", name="Reject", exact=True).click()
    assert "rejected" in page.locator("tbody").text_content().lower()
    assert page.get_by_label("Target").input_value() == "target:B"
    page.get_by_role("button", name="Accept", exact=True).click()
    mappings = page.evaluate("state.fields.rows[0].mappings")
    assert {(m["object_id"], m["status"]) for m in mappings} == {
        ("target:A", "rejected"),
        ("target:B", "accepted"),
    }


def test_rejection_keeps_pending_assistant_suggestion(page):
    page.get_by_role("button", name="Reject", exact=True).click()
    page.evaluate("""() => {
      state.fields.rows[0].mappings.push({subject_id: 'source:field', object_id: 'target:C',
        object_label: 'Assistant C', status: 'suggested', predicate_id: 'skos:closeMatch',
        comment: 'Assistant evidence'});
      document.body.replaceChildren(fieldTable());
    }""")
    assert "Assistant evidence" in page.locator("tbody").text_content()
    assert "target:A" in page.locator("tbody").text_content()
    page.get_by_role("button", name="Accept", exact=True).click()
    assert page.evaluate("sent.at(-1).object_id") == "target:C"
    assert page.evaluate("state.fields.rows[0].mappings[0].status") == "rejected"


@pytest.mark.parametrize("targets", [["B", "C"], ["manual", "B"]])
@pytest.mark.parametrize("decision", ["Accept", "Reject"])
def test_selected_target_evidence_and_decision_stay_in_sync(page, targets, decision):
    assert "Evidence for A" in page.locator("tbody").text_content()
    for target in targets:
        page.get_by_label("Target").select_option("target:" + target)
        expected = "picked by hand" if target == "manual" else "Evidence for " + target
        text = page.locator("tbody").text_content()
        assert expected in text
        assert "Evidence for A" not in text
    page.get_by_role("button", name=decision, exact=True).click()
    sent = page.evaluate("sent.at(-1)")
    assert sent["object_id"] == "target:" + targets[-1]
    assert sent["decision"] == decision.lower()


def test_only_selected_field_has_review_controls(page):
    page.evaluate("""() => {
      const row = state.fields.rows[0];
      state.fields.rows.push({...row, field: {id: 'source:second', code: 'second'}});
      document.body.replaceChildren(fieldTable());
    }""")
    assert page.get_by_role("button", name="Accept", exact=True).count() == 1
    page.get_by_role("button", name="second", exact=True).click()
    assert page.get_by_role("button", name="Accept", exact=True).count() == 1
    page.get_by_role("button", name="Accept", exact=True).click()
    assert page.evaluate("sent.at(-1).subject_id") == "source:second"


def test_manual_match_requires_acceptance(page):
    page.evaluate("""() => {
      state.detail = {type: {id: 'source:type', label: 'Type', parents: [], previous: [],
        iris: [], fields: []}, candidates: [], mappings: []};
      api = async () => ({types: [{id: 'target:manual', label: 'Manual target'}]});
      document.body.replaceChildren(h('section', {id: 'detail'}));
      renderDetail();
    }""")
    page.get_by_text("Find another match", exact=True).click()
    page.get_by_label("Search target types").fill("Manual")
    page.get_by_text("Manual target", exact=True).click()
    assert page.evaluate("sent.length") == 0
    page.get_by_role("button", name="Accept", exact=True).click()
    assert page.evaluate("sent.at(-1).object_id") == "target:manual"
    assert page.evaluate("sent.at(-1).origin") == "manual"


def test_schema_selectors_only_offer_supported_pairs(page):
    page.evaluate("""() => {
      state.info.pairs = [
        {key: 'a', source: 'bam-v0', target: 'bam-v1'},
        {key: 'b', source: 'bam-v0', target: 'pmdco'},
        {key: 'c', source: 'bam-v1', target: 'pmdco'}];
      state.pair = 'a';
      choosePair = async (key) => {state.pair = key; renderPairs();};
      document.body.replaceChildren(h('nav', {id: 'pairs'}));
      renderPairs();
    }""")
    assert page.get_by_label("To schema").locator("option").count() == 2
    page.get_by_label("From schema").select_option("bam-v1")
    assert page.get_by_label("To schema").locator("option").count() == 1
    assert page.evaluate("state.pair") == "c"


def test_accepting_type_updates_field_target_and_undo_clears_it(page):
    page.evaluate("""async () => {
      state.detail = {type: {id: 'source:type'}, mappings: []};
      state.fieldTarget = 'old';
      api = async () => ({});
      toast = () => {};
      reloadDetail = async () => {};
      refreshTypes = async () => {};
      await productionDecide(
        {decision: 'accept', subject_id: 'source:type', object_id: 'target:new'}, 'Accepted');
    }""")
    assert page.evaluate("state.fieldTarget") == "new"
    page.evaluate("""async () => {
      await productionDecide(
        {decision: 'remove', subject_id: 'source:type', object_id: 'target:new'}, 'Undone');
    }""")
    assert page.evaluate("state.fieldTarget") is None


def test_workspace_layout(page, tmp_path):
    root = Path(__file__).parents[1] / "src/schematerial/static"
    page.evaluate(
        "html => { document.body.innerHTML = html; }",
        root.joinpath("index.html").read_text(encoding="utf-8"),
    )
    page.add_style_tag(content=root.joinpath("app.css").read_text(encoding="utf-8"))
    page.evaluate("""() => {
      state.info.pairs = [{key: 'a', source: 'bam-v0', target: 'bam-v1',
        counts: {accepted: 0, suggested: 3}}];
      state.pair = 'a';
      state.detail = {type: {id: 'source:sample', label: 'Sample',
        description: 'A material sample for analysis.',
        parents: [], previous: [], iris: [], fields: [{id: 'source:field'}]},
        candidates: [{subject_id: 'source:sample', object_id: 'target:sample',
          object_label: 'Sample', score: 5, evidence: ['Matching name and structure'],
          review: ['Check required fields']}], mappings: []};
      state.fieldTarget = 'sample';
      state.targetTypes = [{id: 'target:sample', label: 'Sample'}];
      state.types = [{code: 'sample', label: 'Sample', parents: [], status: {}}];
      renderPairs(); renderCounts(); renderTypeList(); renderDetail();
    }""")
    assert page.get_by_text("Check required fields", exact=True).is_visible()
    assert page.get_by_role("button", name="Accept", exact=True).count() == 2
    page.set_viewport_size({"width": 1280, "height": 900})
    page.screenshot(path=tmp_path / "schematerial-desktop.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=tmp_path / "schematerial-mobile.png", full_page=True)


@pytest.mark.parametrize("decision", ["accept", "remove"])
@pytest.mark.parametrize("navigation", ["pair", "source"])
def test_delayed_decision_does_not_change_new_context(page, decision, navigation):
    page.evaluate("""({decision, navigation}) => {
      state.pair = 'bam-v0_to_pmdco';
      state.selected = 'SAMPLE';
      state.toOntology = true;
      state.detail = {type: {id: 'bamv0:SAMPLE'}, mappings: []};
      window.requests = [];
      window.refreshes = 0;
      api = (path, options) => {
        requests.push({path, body: options.body});
        return new Promise(resolve => { window.finishSave = resolve; });
      };
      toast = () => {};
      reloadDetail = refreshTypes = async () => { refreshes += 1; };
      window.pendingDecision = productionDecide({decision, subject_id: 'bamv0:SAMPLE',
        object_id: 'pmdco:PMD_0000933'}, 'Saved');
      if (navigation === 'pair') {
        state.pair = 'bam-v0_to_bam-v1';
        state.toOntology = false;
      } else {
        state.selected = 'OTHER';
        state.detail = {type: {id: 'bamv0:OTHER'}, mappings: []};
      }
      state.fieldTarget = 'CURRENT';
      state.manualTarget = {object_id: 'current:manual'};
    }""", {"decision": decision, "navigation": navigation})
    page.evaluate("async () => { finishSave({}); await pendingDecision; }")
    assert page.evaluate("requests[0].path") == "/api/pairs/bam-v0_to_pmdco/decisions"
    assert page.evaluate("requests[0].body.decision") == decision
    assert page.evaluate("state.fieldTarget") == "CURRENT"
    assert page.evaluate("state.manualTarget.object_id") == "current:manual"
    assert page.evaluate("refreshes") == 0


def test_additional_candidate_stays_open_and_focused(page):
    page.evaluate("""() => {
      state.detail = {type: {id: 'source:type', label: 'Type', parents: [], previous: [],
        iris: [], fields: []}, candidates: ['B', 'C'].map(id => ({
          subject_id: 'source:type', object_id: 'target:' + id, object_label: id,
          score: 1, evidence: ['Evidence for ' + id], review: []
        })), mappings: [{subject_id: 'source:type', object_id: 'target:A',
          object_label: 'A', status: 'accepted', predicate_id: 'skos:closeMatch'}]};
      document.body.replaceChildren(h('section', {id: 'detail'}));
      renderDetail();
    }""")
    page.get_by_text("Add another mapping", exact=True).click()
    choice = page.get_by_label("Match to review")
    choice.focus()
    choice.select_option("target:C")
    assert choice.is_visible()
    assert choice.evaluate("element => element === document.activeElement")
    assert choice.input_value() == "target:C"
    assert page.get_by_role("button", name="Accept", exact=True).is_visible()
    assert "Evidence for C" in page.locator(".match-preview").text_content()
    page.get_by_role("button", name="Accept", exact=True).click()
    assert page.evaluate("sent.at(-1).object_id") == "target:C"


@pytest.mark.parametrize("key", ["Enter", "Space"])
def test_field_toggle_keeps_keyboard_focus(page, key):
    button = page.get_by_role("button", name="field", exact=True)
    button.focus()
    for expanded in ("false", "true"):
        page.keyboard.press(key)
        assert button.get_attribute("aria-expanded") == expanded
        assert button.evaluate("element => element === document.activeElement")
        assert page.locator(".field-editor").count() == (1 if expanded == "true" else 0)
