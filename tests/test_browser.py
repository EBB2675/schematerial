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
        yield page
        browser.close()


def test_rejecting_candidate_keeps_alternative_and_rejection(page):
    page.get_by_role("button", name="Reject", exact=True).click()
    assert "rejected" in page.locator("tbody").inner_text().lower()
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
    assert "Assistant evidence" in page.locator("tbody").inner_text()
    assert "target:A" in page.locator("tbody").inner_text()
    page.get_by_role("button", name="Accept", exact=True).click()
    assert page.evaluate("sent.at(-1).object_id") == "target:C"
    assert page.evaluate("state.fields.rows[0].mappings[0].status") == "rejected"


@pytest.mark.parametrize("targets", [["B", "C"], ["manual", "B"]])
@pytest.mark.parametrize("decision", ["Accept", "Reject"])
def test_selected_target_evidence_and_decision_stay_in_sync(page, targets, decision):
    assert "Evidence for A" in page.locator("tbody").inner_text()
    for target in targets:
        page.get_by_label("Target").select_option("target:" + target)
        expected = "picked by hand" if target == "manual" else "Evidence for " + target
        text = page.locator("tbody").inner_text()
        assert expected in text
        assert "Evidence for A" not in text
    page.get_by_role("button", name=decision, exact=True).click()
    sent = page.evaluate("sent.at(-1)")
    assert sent["object_id"] == "target:" + targets[-1]
    assert sent["decision"] == decision.lower()
