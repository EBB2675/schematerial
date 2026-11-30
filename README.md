# schematerial

Map bam-masterdata v0 to v1, and bam-masterdata to PMDco, in your browser.

schematerial has two modes that work on the same review table:

- **Matcher** (lexical and structural). Works offline and without an account. It
  compares names, descriptions and declared links, and checks the structure:
  data types, units (with Pint), single value vs list, required fields,
  qualifiers like minimum vs maximum, field overlap between types, and the
  PMDco class hierarchy.
- **Assistant** (agentic). A chat that reads the schemas, runs the matcher,
  checks pairs and adds suggestions. Sign in with your ChatGPT account to use
  your ChatGPT plan, or use an OpenAI API key.

Nothing goes into the crosswalk as accepted unless you accept it.

## Install and start

Needs Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```bash
git clone git@github.com:EBB2675/schematerial.git
cd schematerial
uv venv
source .venv/bin/activate
uv pip install -e .
schematerial
```

Next time, run `source .venv/bin/activate` first, then `schematerial`. (On
Windows: `.venv\Scripts\activate`.)

`schematerial` opens the interface in your browser. It works in the current
folder; give another folder with `schematerial path/to/project`. Stop it with
Ctrl+C.

Choose your **From** and **To** schemas, then select a source type. Review one
suggested match at a time; **Find another match** lets you search and preview a
manual choice before accepting it. Accepting a type mapping selects its target
for field comparison. Select a field row to review its suggestion, relationship,
and evidence. Additional type mappings remain available under **Add another mapping**.
Use **Export** to download the current direction as SSSOM.

Before you review, add your ORCID in **Settings**. It goes into the crosswalk
as the reviewer.

## What you map

| Direction | Types | Fields |
|---|---|---|
| bam-masterdata v0 → v1 | object types | property assignments, compared with one target type |
| bam-masterdata v1 → PMDco | object types → classes | properties → classes |
| bam-masterdata v0 → PMDco | object types → classes | properties → classes |

bam-masterdata 0.19.0 is read in-process through its Schema Explorer exporter.
PMDco 3.1.2 ships with schematerial (the unmodified release file, CC BY 4.0).

The matcher treats what the sources already declare as evidence: v1's
`prev_versions` (which v0 type or property a v1 element replaces) and the IRIs
that bam-masterdata attaches to types and properties.

## The crosswalk files

One SSSOM TSV file per direction, in `mappings/`:

```
mappings/bam-v0_to_bam-v1.sssom.tsv
mappings/bam-v1_to_pmdco.sssom.tsv
mappings/bam-v0_to_pmdco.sssom.tsv
```

The review state uses standard SSSOM fields only:

| State | How it is written |
|---|---|
| suggested | no `reviewer_id` |
| accepted | `reviewer_id` set |
| rejected | `reviewer_id` set and `predicate_modifier` = `Not` |

`mapping_justification` says where a mapping came from:
`semapv:BackgroundKnowledgeBasedMatching` (the source declares it),
`semapv:CompositeMatching` (names and structure),
`semapv:LexicalMatching` (names only), `semapv:AgentBasedMatching` (the
assistant), `semapv:ManualMappingCuration` (picked by hand). There is one row
per subject and object; a new decision replaces the row, so keep the files in
version control to see the history.

Identifiers are CURIEs: `bamv0:SAMPLE`, `bamv1:SAMPLE/$NAME` (field `$NAME` of
type `SAMPLE`), `pmdco:PMD_0000933`, `obo:BFO_0000015`. The file header holds
the prefix map. bam-masterdata has no IRIs of its own, so `bamv0:` and `bamv1:`
expand to `urn:bam-masterdata:v0:` and `urn:bam-masterdata:v1:`.

New crosswalks default to CC0 1.0; Settings changes this default for new files only.
Existing files retain their license and mapping-set metadata. To intentionally change
an existing crosswalk's license, edit that file's `#license:` header while the app is
closed. Invalid YAML metadata is reported without overwriting the file.

## The assistant

Open it with **Assistant** in the top bar.

**With your ChatGPT plan.** Click **Continue with ChatGPT** and sign in. This
follows OpenAI's guide for open-source apps
([Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source)).
Your browser comes back to schematerial on `127.0.0.1`. The tokens are stored
in `~/.config/schematerial/chatgpt.json`, readable only by you; they never go
to the browser. Usage counts against your ChatGPT plan; see
[your usage](https://chatgpt.com/settings/usage).

ChatGPT workspace plans can block this. If the sign-in says your organization
restricts access, use a personal account or ask the workspace admin.

**With an API key.** Set `OPENAI_API_KEY` before you start schematerial. To use
another server that offers the OpenAI Responses API, also set
`OPENAI_BASE_URL`.

The assistant sees which type you are looking at. It can list and read types,
run the matcher, check a pair and add suggestions. It cannot accept or reject
anything, and it cannot overwrite your decisions. Conversations are kept in
`.schematerial/chats/` in the project folder, which is not meant for version
control.

## For developers

```bash
uv pip install -e ".[dev]"
python -m playwright install --with-deps chromium
pytest -q
ruff check src tests
```

The tests run the sign-in, refresh and chat against a local stand-in for
OpenAI's endpoints (`tests/fake_openai.py`), so they need no account.

```
src/schematerial/
  sources/     bam-masterdata v0/v1 and PMDco, read into one model
  matching/    the lexical and structural matcher
  crosswalk.py SSSOM read and write
  agent/       ChatGPT sign-in, model providers, tools, conversation
  server.py    the local web server
  static/      the interface (plain HTML, CSS and JavaScript, no build step)
```

A new model provider only needs `models()` and `stream()`; see
`agent/providers.py`.
