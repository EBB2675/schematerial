// schematerial interface: review the matcher's candidates, and talk to the assistant.
// Plain modules, no build step. Tokens never come here; the local server keeps them.

const $ = (selector) => document.querySelector(selector);
const USAGE_LINK = "https://chatgpt.com/settings/usage";

const state = {
  info: null, pair: null, types: [], best: {}, filter: "", show: "all",
  selected: null, detail: null, targetTypes: [], fieldTarget: null, fields: null,
  assistant: false, chat: { messages: [], busy: false, provider: null, model: "", models: [] },
};

// --- helpers --------------------------------------------------------------------------

function h(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) element.addEventListener(key.slice(2), value);
    else if (key === "class") element.className = value;
    else if (key === "html") element.innerHTML = value;
    else element.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    element.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return element;
}

async function api(path, options = {}) {
  const init = { ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) } };
  if (init.body && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const response = await fetch(path, init);
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!response.ok) {
    const message = data?.detail || data?.message || `HTTP ${response.status}`;
    const error = new Error(typeof message === "string" ? message : JSON.stringify(message));
    error.data = data;
    throw error;
  }
  return data;
}

function toast(message, bad = false) {
  const element = $("#toast");
  element.textContent = message;
  element.className = bad ? "toast bad" : "toast";
  element.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { element.hidden = true; }, bad ? 6000 : 2500);
}

const escapeHtml = (text) => text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const richText = (text) => escapeHtml(text)
  .replace(/`([^`]+)`/g, "<code>$1</code>")
  .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
const pairInfo = () => state.info.pairs.find((pair) => pair.key === state.pair);
const enc = encodeURIComponent;

function scoreBar(score) {
  const width = Math.max(4, Math.min(100, (score / 6) * 100));
  return h("span", { class: "score", title: `score ${score}` }, h("i", { style: `width:${width}%` }));
}

function predicateSelect(value = "skos:closeMatch") {
  const select = h("select", { class: "predicate", "aria-label": "Predicate" });
  for (const predicate of state.info.predicates) {
    select.append(h("option", { value: predicate, selected: predicate === value }, predicate.replace("skos:", "")));
  }
  return select;
}

function reasons(candidate) {
  return h("ul", { class: "reasons" },
    (candidate.evidence || []).map((text) => h("li", { class: "for" }, text)),
    (candidate.review || []).map((text) => h("li", { class: "check" }, text)));
}

function statusTag(row) {
  const who = row.mapping_justification === "semapv:AgentBasedMatching" ? " by assistant" : "";
  return h("span", { class: `tag ${row.status}` }, row.status + (row.status === "suggested" ? who : ""));
}

// --- loading ------------------------------------------------------------------------------

async function loadInfo() {
  state.info = await api("/api/state");
  renderPairs();
  renderCounts();
}

function readHash() {
  const params = new URLSearchParams(location.hash.slice(1));
  return { pair: params.get("pair"), type: params.get("type") };
}

function writeHash() {
  const params = new URLSearchParams();
  params.set("pair", state.pair);
  if (state.selected) params.set("type", state.selected);
  history.replaceState(null, "", `#${params}`);
}

async function choosePair(key, typeCode = null) {
  state.pair = key;
  state.selected = null; state.detail = null; state.fields = null; state.best = {};
  renderPairs();
  $("#detail").replaceChildren(h("div", { class: "empty" }, "Loading the schemas…"));
  const [types, targets] = await Promise.all([
    api(`/api/pairs/${key}/types`),
    api(`/api/pairs/${key}/search?q=&limit=50`),
  ]);
  state.types = types.types;
  state.toOntology = types.to_ontology;
  state.targetTypes = targets.types;
  $("#download").href = `/api/pairs/${key}/download`;
  renderTypeList();
  $("#detail").replaceChildren(h("div", { class: "empty" }, `Pick a ${types.source} type on the left.`));
  if (typeCode && state.types.some((item) => item.code === typeCode)) selectType(typeCode);
  else writeHash();
  renderAssistant();
  loadChat();
  api(`/api/pairs/${key}/best`).then((best) => {
    if (state.pair === key) { state.best = best; renderTypeList(); }
  }).catch(() => {});
}

async function refreshTypes() {
  const types = await api(`/api/pairs/${state.pair}/types`);
  state.types = types.types;
  renderTypeList();
  await loadInfo();
}

async function selectType(code) {
  state.selected = code;
  writeHash();
  renderTypeList();
  $("#detail").replaceChildren(h("div", { class: "loading" }, "Running the matcher…"));
  state.detail = await api(`/api/pairs/${state.pair}/types/${enc(code)}`);
  const accepted = state.detail.mappings.find((row) => row.subject_id === state.detail.type.id && row.status === "accepted");
  const first = state.detail.candidates[0];
  if (!state.toOntology) {
    const pick = accepted?.object_id || first?.object_id || null;
    state.fieldTarget = pick ? pick.split(":").slice(1).join(":") : null;
  }
  await loadFields();
  renderDetail();
  renderAssistantFocus();
}

async function loadFields() {
  state.fields = null;
  if (!state.selected) return;
  if (!state.toOntology && !state.fieldTarget) return;
  const target = state.toOntology ? "" : `&target=${enc(state.fieldTarget)}`;
  state.fields = await api(`/api/pairs/${state.pair}/fields?source=${enc(state.selected)}${target}`);
}

async function reloadDetail() {
  if (!state.selected) return;
  state.detail = await api(`/api/pairs/${state.pair}/types/${enc(state.selected)}`);
  await loadFields();
  renderDetail();
}

// --- decisions ---------------------------------------------------------------------------

async function decide(body, done) {
  try {
    await api(`/api/pairs/${state.pair}/decisions`, { method: "POST", body });
    toast(done);
    await Promise.all([reloadDetail(), refreshTypes()]);
  } catch (error) {
    if (/Settings/.test(error.message)) { toast(error.message, true); openSettings(); }
    else toast(error.message, true);
  }
}

// --- rendering: header and list -------------------------------------------------------------

function renderPairs() {
  const nav = $("#pairs");
  nav.replaceChildren(...state.info.pairs.map((pair) => h("button", {
    class: pair.key === state.pair ? "on" : "", onclick: () => choosePair(pair.key),
  }, pair.title)));
}

function renderCounts() {
  const pair = state.pair && pairInfo();
  if (!pair) return;
  const { accepted, suggested, rejected } = pair.counts;
  $("#counts").textContent = `${accepted} accepted · ${suggested} suggested · ${rejected} rejected`;
}

function renderTypeList() {
  const list = $("#type-list");
  const filter = state.filter.toLowerCase();
  const items = state.types.filter((item) => {
    if (filter && !`${item.label} ${item.code}`.toLowerCase().includes(filter)) return false;
    const done = (item.status.type_accepted || 0) > 0;
    if (state.show === "open" && done) return false;
    if (state.show === "done" && !done) return false;
    return true;
  });
  list.replaceChildren(...items.map((item) => {
    const best = state.best[item.code];
    const marks = h("span", { class: "marks" },
      item.status.type_accepted ? h("span", { class: "dot accepted", title: "type mapping accepted" }, "✓") : null,
      item.status.suggested ? h("span", { class: "dot suggested", title: "suggestions to review" }, item.status.suggested) : null,
      !item.status.type_accepted && best ? h("span", { class: "dot best", title: `matcher: ${best.object_label}` }, best.object_label.slice(0, 14)) : null);
    return h("li", { class: item.code === state.selected ? "on" : "", onclick: () => selectType(item.code) },
      h("span", { class: "name" }, item.label), marks,
      h("span", { class: "code mono" }, item.code + (item.parents.length ? ` < ${item.parents[0]}` : "")));
  }));
}

// --- rendering: the selected type -------------------------------------------------------------

function renderDetail() {
  const { type, candidates, mappings } = state.detail;
  const typeRows = mappings.filter((row) => row.subject_id === type.id);
  const decidedTargets = new Set(typeRows.map((row) => row.object_id));
  const facts = [];
  if (type.parents.length) facts.push(`parent: ${type.parents.join(", ")}`);
  if (type.previous.length) facts.push(`replaces: ${type.previous.join(", ")}`);
  for (const iri of type.iris) facts.push(`IRI: ${iri}`);
  facts.push(`${type.fields.length} fields`);

  const sections = [
    h("h1", {}, type.label),
    h("div", { class: "sub mono" }, type.id),
    type.description ? h("p", { class: "desc" }, type.description) : null,
    h("div", { class: "facts" }, facts.map((fact) => h("span", { class: "fact" }, fact))),
    h("h2", {}, "Type mapping", h("span", { class: "hint" }, `to ${state.toOntology ? "an ontology class" : "a target type"}`)),
    typeRows.map(mappingCard),
    candidates.filter((c) => !decidedTargets.has(c.object_id)).map((c) => candidateCard(c)),
    !candidates.length && !typeRows.length ? h("p", { class: "sub" }, "The matcher found nothing with enough in common. Search by hand, or ask the assistant.") : null,
    manualPicker(type.id),
    fieldsSection(),
  ];
  $("#detail").replaceChildren(...sections.flat().filter(Boolean));
}

function mappingCard(row) {
  const predicate = predicateSelect(row.predicate_id);
  const actions = row.status === "suggested"
    ? [predicate,
       h("button", { class: "button small good", onclick: () => decide({ decision: "accept", origin: "row", subject_id: row.subject_id, object_id: row.object_id, predicate: predicate.value }, "Accepted") }, "Accept"),
       h("button", { class: "button small bad", onclick: () => decide({ decision: "reject", origin: "row", subject_id: row.subject_id, object_id: row.object_id, predicate: predicate.value }, "Rejected") }, "Reject")]
    : [h("span", { class: "mono" }, (row.predicate_modifier === "Not" ? "not " : "") + row.predicate_id.replace("skos:", "")),
       h("button", { class: "button small ghost", onclick: () => decide({ decision: "remove", subject_id: row.subject_id, object_id: row.object_id }, "Undone") }, "Undo")];
  return h("div", { class: "card" },
    h("div", { class: "card-head" }, statusTag(row), h("span", { class: "title" }, row.object_label || row.object_id),
      h("span", { class: "mono sub" }, row.object_id), h("span", { class: "actions" }, actions)),
    row.comment ? h("div", { class: "reasons" }, row.comment) : null,
    row.confidence ? h("div", { class: "sub" }, `assistant confidence ${row.confidence}`) : null);
}

function candidateCard(candidate) {
  const predicate = predicateSelect("skos:closeMatch");
  const send = (decision) => decide({ decision, origin: "matcher", subject_id: candidate.subject_id, object_id: candidate.object_id, predicate: predicate.value }, decision === "accept" ? "Accepted" : "Rejected");
  return h("div", { class: "card" },
    h("div", { class: "card-head" },
      candidate.declared ? h("span", { class: "tag declared", title: "the source itself states this link" }, "declared") : h("span", { class: "tag" }, "matcher"),
      h("span", { class: "title" }, candidate.object_label), h("span", { class: "mono sub" }, candidate.object_id),
      scoreBar(candidate.score),
      h("span", { class: "actions" }, predicate,
        h("button", { class: "button small good", onclick: () => send("accept") }, "Accept"),
        h("button", { class: "button small bad", onclick: () => send("reject") }, "Reject"))),
    reasons(candidate));
}

function manualPicker(subjectId) {
  const input = h("input", { type: "search", placeholder: "Map by hand: search target types", "aria-label": "Search target types" });
  const results = h("ul", { class: "results", hidden: true });
  const predicate = predicateSelect();
  let timer = null;
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!input.value.trim()) { results.hidden = true; return; }
      const found = await api(`/api/pairs/${state.pair}/search?q=${enc(input.value)}&limit=15`);
      results.replaceChildren(...found.types.map((item) => h("li", {
        onclick: () => {
          results.hidden = true; input.value = "";
          decide({ decision: "accept", origin: "manual", subject_id: subjectId, object_id: item.id, predicate: predicate.value }, "Accepted");
        },
      }, h("strong", {}, item.label), " ", h("span", { class: "mono sub" }, item.id))));
      results.hidden = !found.types.length;
    }, 200);
  });
  return h("div", { class: "manual" }, input, predicate, results);
}

function fieldsSection() {
  const type = state.detail.type;
  if (!type.fields.length) return null;
  const head = h("h2", {}, "Fields", h("span", { class: "hint" }, state.toOntology ? "to ontology classes" : "compared with one target type"));
  if (!state.toOntology) {
    const select = h("select", { "aria-label": "Target type for fields" },
      h("option", { value: "" }, "Choose the target type"),
      state.targetTypes.map((item) => h("option", { value: item.id.split(":").slice(1).join(":"), selected: state.fieldTarget === item.id.split(":").slice(1).join(":") }, `${item.label} (${item.id})`)));
    select.addEventListener("change", async () => {
      state.fieldTarget = select.value || null;
      await loadFields();
      renderDetail();
    });
    const pick = h("div", { class: "target-pick" }, h("span", { class: "sub" }, "Compare the fields with"), select);
    if (!state.fieldTarget) return [head, pick];
    return [head, pick, fieldTable()];
  }
  return [head, fieldTable()];
}

function fieldTable() {
  if (!state.fields) return h("div", { class: "loading" }, "Comparing fields…");
  const targetFields = state.fields.target_fields;
  const rows = state.fields.rows.map((row) => {
    const field = row.field;
    const decided = row.mappings.filter((m) => m.status !== "suggested");
    const suggested = row.mappings.filter((m) => m.status === "suggested");
    const best = row.candidates.find((c) => !row.mappings.some((m) => m.object_id === c.object_id));
    const source = h("td", {},
      h("div", { class: "mono" }, field.code),
      h("div", { class: "meta" }, [field.label !== field.code ? field.label : null, field.data_type, field.units, field.multivalued ? "list" : null, field.mandatory ? "required" : null].filter(Boolean).join(" · ")));
    let proposal, actions;
    if (decided.some((m) => m.status === "accepted")) {
      proposal = h("td", {}, decided.map((m) => h("div", {}, statusTag(m), " ", h("span", { class: "mono" }, m.object_id.split("/").pop()), " ", h("span", { class: "meta" }, m.predicate_id.replace("skos:", "")))));
      actions = h("td", { class: "actions" }, decided.map((m) => h("button", { class: "button small ghost", onclick: () => decide({ decision: "remove", subject_id: m.subject_id, object_id: m.object_id }, "Undone") }, "Undo")));
    } else if (suggested.length) {
      const m = suggested[0];
      const predicate = predicateSelect(m.predicate_id);
      proposal = h("td", {}, statusTag(m), " ", h("span", { class: "mono" }, m.object_label || m.object_id), h("div", { class: "meta" }, m.comment));
      actions = h("td", { class: "actions" }, predicate,
        h("button", { class: "button small good", onclick: () => decide({ decision: "accept", origin: "row", subject_id: m.subject_id, object_id: m.object_id, predicate: predicate.value }, "Accepted") }, "Accept"),
        h("button", { class: "button small bad", onclick: () => decide({ decision: "reject", origin: "row", subject_id: m.subject_id, object_id: m.object_id, predicate: predicate.value }, "Rejected") }, "Reject"));
    } else {
      const options = [...row.candidates.filter((c) => c === best || !row.mappings.some((m) => m.object_id === c.object_id))];
      const select = h("select", { class: "predicate", "aria-label": "Target" },
        options.map((c) => h("option", { value: c.object_id, "data-origin": "matcher" }, `${c.object_label} (${c.score})`)),
        !state.toOntology && targetFields.length ? h("optgroup", { label: "Any target field" },
          targetFields.map((t) => h("option", { value: t.id, "data-origin": "manual" }, `${t.code}${t.units ? ` [${t.units}]` : ""}`))) : null);
      const predicate = predicateSelect("skos:closeMatch");
      const why = h("div", {}, best ? reasons(best) : h("div", { class: "meta" }, row.ruled.length ? `ruled out: ${row.ruled.slice(0, 2).map((r) => r.reason).join("; ")}` : "no candidate"));
      proposal = h("td", {}, options.length || targetFields.length ? select : null, why);
      const send = (decision) => {
        const option = select.selectedOptions[0];
        if (!option) return;
        decide({ decision, origin: option.dataset.origin, subject_id: field.id, object_id: option.value, predicate: predicate.value }, decision === "accept" ? "Accepted" : "Rejected");
      };
      select.addEventListener("change", () => {
        const chosen = select.selectedOptions[0]?.dataset.origin === "matcher" ? row.candidates.find((c) => c.object_id === select.value) : null;
        why.replaceChildren(chosen ? reasons(chosen) : h("div", { class: "meta" }, "picked by hand"));
      });
      actions = (options.length || targetFields.length) ? h("td", { class: "actions" }, predicate,
        h("button", { class: "button small good", onclick: () => send("accept") }, "Accept"),
        h("button", { class: "button small bad", onclick: () => send("reject") }, "Reject")) : h("td", {});
    }
    if (!decided.some((m) => m.status === "accepted")) {
      for (const m of decided) {
        proposal.append(h("div", {}, statusTag(m), " ", h("span", { class: "mono" }, m.object_id)));
        actions.append(h("button", { class: "button small ghost", onclick: () => decide({ decision: "remove", subject_id: m.subject_id, object_id: m.object_id }, "Undone") }, "Undo"));
      }
    }
    return h("tr", { class: decided.some((m) => m.status === "accepted") ? "decided" : "" }, source, proposal, actions);
  });
  return h("table", { class: "fields" },
    h("thead", {}, h("tr", {}, h("th", {}, "Source field"), h("th", {}, "Proposal"), h("th", {}, ""))),
    h("tbody", {}, rows));
}

// --- the assistant --------------------------------------------------------------------------

function providersAvailable() {
  return state.info.providers.filter((provider) => provider.available);
}

function renderAssistant() {
  const panel = $("#assistant");
  panel.hidden = !state.assistant;
  $("#layout").classList.toggle("with-assistant", state.assistant);
  $("#toggle-assistant").setAttribute("aria-pressed", String(state.assistant));
  if (!state.assistant || !state.pair) return;
  const available = providersAvailable();
  if (!available.length) {
    panel.replaceChildren(
      h("div", { class: "assistant-head" }, h("span", { class: "title" }, "Assistant")),
      h("div", { class: "offer" },
        h("h3", {}, "Use your ChatGPT plan"),
        h("p", {}, "Complete eligible AI requests in this app with usage included in your ChatGPT plan or credits balance."),
        h("button", { class: "button chatgpt", onclick: startSignIn }, "Continue with ChatGPT"),
        h("p", { class: "sub", style: "margin-top:12px" }, "Or set OPENAI_API_KEY before you start schematerial to use an API key instead. The matcher works without either.")));
    return;
  }
  if (!state.chat.provider || !available.some((p) => p.key === state.chat.provider)) {
    state.chat.provider = (available.find((p) => p.key === state.info.settings.provider) || available[0]).key;
    loadModels();
  }
  const providerSelect = available.length > 1 ? h("select", { "aria-label": "Provider" },
    available.map((p) => h("option", { value: p.key, selected: p.key === state.chat.provider }, p.label))) : null;
  providerSelect?.addEventListener("change", () => {
    state.chat.provider = providerSelect.value;
    api("/api/settings", { method: "PUT", body: { provider: state.chat.provider } }).catch(() => {});
    loadModels();
    renderAssistant();
  });
  const modelSelect = h("select", { id: "model", "aria-label": "Model" },
    state.chat.models.length ? state.chat.models.map((m) => h("option", { value: m.slug, selected: m.slug === state.chat.model }, m.name)) : h("option", { value: "" }, "Loading models…"));
  modelSelect.addEventListener("change", () => {
    state.chat.model = modelSelect.value;
    api("/api/settings", { method: "PUT", body: { model: state.chat.model } }).catch(() => {});
  });
  const usesPlan = state.info.providers.find((p) => p.key === state.chat.provider)?.uses_plan;
  const input = h("textarea", { id: "chat-input", placeholder: "Ask about this mapping, or ask for suggestions", "aria-label": "Message" });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); sendChat(); }
  });
  panel.replaceChildren(
    h("div", { class: "assistant-head" }, h("span", { class: "title" }, "Assistant"),
      h("span", { class: "right" }, providerSelect,
        h("button", { class: "button small ghost", onclick: clearChat, title: "Start a new conversation" }, "New chat"))),
    h("div", { class: "messages", id: "messages" }),
    h("div", { class: "composer" },
      h("div", { class: "focus-note", id: "focus-note" }),
      input,
      h("div", { class: "composer-row" }, modelSelect,
        usesPlan ? h("span", { class: "plan" }, "Using ChatGPT plan · ", h("a", { href: USAGE_LINK, target: "_blank", rel: "noopener" }, "Manage usage")) : null,
        h("button", { class: "button", id: "send", style: "margin-left:auto", onclick: sendChat, disabled: state.chat.busy }, "Send"))));
  renderMessages();
  renderAssistantFocus();
}

function renderAssistantFocus() {
  const note = $("#focus-note");
  if (!note) return;
  note.textContent = state.selected ? `The assistant sees that you are looking at ${state.selected}${state.fieldTarget && !state.toOntology ? ` and ${state.fieldTarget}` : ""}.` : "";
}

function renderMessages() {
  const box = $("#messages");
  if (!box) return;
  if (!state.chat.messages.length) {
    box.replaceChildren(h("div", { class: "sub" }, "The assistant reads the schemas, runs the matcher and adds suggestions for you to accept or reject. Try: “Suggest mappings for the fields of this type.”"));
    return;
  }
  box.replaceChildren(...state.chat.messages.map((message) => {
    if (message.role === "tool") {
      let detail = "";
      try { const args = JSON.parse(message.arguments || "{}"); detail = Object.values(args).filter((v) => typeof v === "string" && v).slice(0, 2).join(", "); } catch { /* partial */ }
      const label = message.summary ? `${message.name}: ${message.summary}` : `${message.name}${detail ? ` (${detail})` : ""}`;
      return h("div", { class: `msg from-tool${message.ok === false ? " failed" : ""}` }, label);
    }
    if (message.role === "error") return h("div", { class: "msg from-error" }, message.text);
    return h("div", { class: `msg from-${message.role}`, html: richText(message.text || "") });
  }));
  box.scrollTop = box.scrollHeight;
}

async function loadChat() {
  if (!state.pair) return;
  const data = await api(`/api/pairs/${state.pair}/chat`);
  state.chat.messages = data.messages;
  renderMessages();
}

async function clearChat() {
  const data = await api(`/api/pairs/${state.pair}/chat`, { method: "DELETE" });
  state.chat.messages = data.messages;
  renderMessages();
}

async function loadModels() {
  state.chat.models = [];
  try {
    const data = await api(`/api/models?provider=${state.chat.provider}`);
    state.chat.models = data.models;
    const saved = state.info.settings.model;
    state.chat.model = data.models.some((m) => m.slug === saved) ? saved : data.models[0]?.slug || "";
  } catch (error) {
    showProblem(error.data || { message: error.message });
  }
  renderAssistant();
}

async function sendChat() {
  const input = $("#chat-input");
  const text = input?.value.trim();
  if (!text || state.chat.busy) return;
  if (!state.chat.model) { toast("Choose a model first.", true); return; }
  input.value = "";
  state.chat.busy = true;
  $("#send").disabled = true;
  state.chat.messages.push({ role: "user", text });
  let current = null;
  renderMessages();
  const focus = state.selected ? { source_type: state.selected, target_type: state.toOntology ? "" : (state.fieldTarget || "") } : null;
  try {
    const response = await fetch(`/api/pairs/${state.pair}/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, focus, provider: state.chat.provider, model: state.chat.model }),
    });
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `HTTP ${response.status}`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let suggested = false;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n\n")) >= 0) {
        const chunk = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        if (!chunk.startsWith("data:")) continue;
        const event = JSON.parse(chunk.slice(5));
        if (event.type === "text") {
          if (!current) { current = { role: "assistant", text: "" }; state.chat.messages.push(current); }
          current.text += event.delta;
        } else if (event.type === "tool") {
          current = null;
          state.chat.messages.push({ role: "tool", name: event.name, arguments: event.arguments });
        } else if (event.type === "tool_done") {
          const last = [...state.chat.messages].reverse().find((m) => m.role === "tool" && m.name === event.name && m.ok === undefined);
          if (last) { last.ok = event.ok; if (event.summary) last.summary = event.summary; }
        } else if (event.type === "suggested") {
          suggested = true;
        } else if (event.type === "error") {
          showProblem(event);
          if (!["usage_limit"].includes(event.kind)) state.chat.messages.push({ role: "error", text: event.message });
        }
        renderMessages();
      }
    }
    if (suggested) await Promise.all([reloadDetail(), refreshTypes()]);
  } catch (error) {
    state.chat.messages.push({ role: "error", text: error.message });
    renderMessages();
  } finally {
    state.chat.busy = false;
    const button = $("#send");
    if (button) button.disabled = false;
  }
}

function showProblem(problem) {
  if (problem.kind === "usage_limit") {
    showDialog(h("div", { class: "dialog-body" }, h("h2", {}, problem.title || "Usage limit reached"), h("p", {}, problem.message)),
      [h("a", { class: "button", href: USAGE_LINK, target: "_blank", rel: "noopener" }, "Manage usage"),
       h("button", { class: "button ghost", onclick: closeDialog }, "Close")]);
  } else if (problem.kind === "sign_in") {
    toast(problem.message, true);
    loadInfo().then(renderAssistant);
  } else if (problem.message) {
    toast(problem.message, true);
  }
}

async function startSignIn() {
  try {
    const { url } = await api("/api/chatgpt/start", { method: "POST" });
    try { sessionStorage.setItem("schematerial-return", location.hash); } catch { /* private mode */ }
    location.href = url;
  } catch (error) {
    toast(error.message, true);
  }
}

// --- dialogs ----------------------------------------------------------------------------------

function showDialog(body, actions) {
  const dialog = $("#dialog");
  dialog.replaceChildren(body, h("div", { class: "dialog-actions" }, actions));
  if (!dialog.open) dialog.showModal();
}

function closeDialog() { $("#dialog").close(); }

function showDisclosure() {
  showDialog(h("div", { class: "dialog-body" },
    h("h2", {}, "You're using your ChatGPT plan"),
    h("p", {}, "Eligible usage in this app uses your ChatGPT plan. Manage usage in your ",
      h("a", { href: USAGE_LINK, target: "_blank", rel: "noopener" }, "ChatGPT settings"), ".")),
  [h("button", { class: "button", onclick: async () => { closeDialog(); await api("/api/chatgpt/disclosure-seen", { method: "POST" }); await loadInfo(); } }, "Got it")]);
}

function openSettings() {
  const settings = state.info.settings;
  const account = state.info.account;
  const reviewer = h("input", { value: settings.reviewer_id, placeholder: "0000-0000-0000-0000 or a URL" });
  const name = h("input", { value: settings.reviewer_label, placeholder: "Your name" });
  const license = h("input", { value: settings.license });
  const accountPart = account.signed_in
    ? h("div", {}, h("p", {}, "Signed in with ChatGPT", account.email ? ` as ${account.email}` : "", account.plan_usage ? "" : " (plan usage not granted)"),
        h("div", { style: "display:flex;gap:8px" },
          h("button", { class: "button ghost small", onclick: async () => { const r = await api("/api/chatgpt/sign-out", { method: "POST" }); toast(r.revoked ? "Signed out" : "Signed out here. OpenAI did not confirm the revocation; you can disconnect the app in ChatGPT settings.", !r.revoked); await loadInfo(); closeDialog(); renderAssistant(); } }, "Sign out"),
          h("button", { class: "button ghost small", onclick: async () => { await api("/api/chatgpt/forget", { method: "POST" }); await loadInfo(); closeDialog(); renderAssistant(); toast("Signed out. The next sign-in can use another account."); } }, "Use another account")))
    : h("div", {}, h("p", { class: "sub" }, "Use your ChatGPT plan for the assistant."), h("button", { class: "button chatgpt small", onclick: startSignIn }, "Continue with ChatGPT"));
  showDialog(h("div", { class: "dialog-body" },
    h("h2", {}, "Settings"),
    h("label", {}, "Your ORCID (written as reviewer into the crosswalk)", reviewer),
    h("label", {}, "Your name", name),
    h("label", {}, "Default license for new crosswalk files", license),
    h("h2", { style: "margin-top:18px" }, "Assistant"), accountPart),
  [h("button", { class: "button ghost", onclick: closeDialog }, "Cancel"),
   h("button", { class: "button", onclick: async () => {
     try {
       await api("/api/settings", { method: "PUT", body: { reviewer_id: reviewer.value, reviewer_label: name.value, license: license.value } });
       await loadInfo(); closeDialog(); toast("Saved");
     } catch (error) { toast(error.message, true); }
   } }, "Save")]);
}

// --- start ------------------------------------------------------------------------------------

async function start() {
  $("#type-filter").addEventListener("input", (event) => { state.filter = event.target.value; renderTypeList(); });
  for (const button of document.querySelectorAll(".seg button")) {
    button.addEventListener("click", () => {
      state.show = button.dataset.show;
      document.querySelectorAll(".seg button").forEach((b) => b.classList.toggle("on", b === button));
      renderTypeList();
    });
  }
  $("#toggle-assistant").addEventListener("click", () => { state.assistant = !state.assistant; renderAssistant(); });
  $("#open-settings").addEventListener("click", openSettings);
  await loadInfo();
  const params = new URLSearchParams(location.search);
  if (params.has("signed_in")) {
    state.assistant = true;
    let back = "";
    try { back = sessionStorage.getItem("schematerial-return") || ""; sessionStorage.removeItem("schematerial-return"); } catch { /* private mode */ }
    history.replaceState(null, "", location.pathname + (location.hash || back));
  }
  const wanted = readHash();
  await choosePair(state.info.pairs.some((p) => p.key === wanted.pair) ? wanted.pair : state.info.pairs[0].key, wanted.type);
  if (state.info.account.plan_usage && !state.info.account.disclosure_seen) showDisclosure();
  if (!state.info.settings.reviewer_id) toast("Add your ORCID in Settings before you accept or reject mappings.");
}

start().catch((error) => {
  $("#detail").replaceChildren(h("div", { class: "empty" }, `Could not start: ${error.message}`));
});
