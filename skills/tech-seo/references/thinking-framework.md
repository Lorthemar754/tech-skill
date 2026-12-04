# The 10-Principle Synthesis Framework

The method used to turn raw findings into recommendations. A deep page
review (`/tech-seo page`) walks all ten principles before it emits an action
plan. The list-driven scans (`/tech-seo cannibal`, `/tech-seo content-audit`)
pass at least THINK + ACCEPT for every cluster or comment they write.

| Phase | Principles |
|---|---|
| **PERCEIVE** | OBSERVE (external) · OBSERVE (internal) · LISTEN |
| **ANALYZE** | THINK · CONNECT (lateral) · CONNECT (system) |
| **VALIDATE** | FEEL · ACCEPT |
| **ACT** | CREATE · GROW |

A recommendation that has not passed through all four phases is a finding,
not a recommendation.

---

## PERCEIVE

### 1. OBSERVE: the external input

Collect signals without interpreting them:

- Raw and rendered HTML (`tech-seo run page_audit.py`, `render_page.py`)
- Structured data actually present on the page
- Editorial copy as extracted (`main_copy`), not the raw word count
- Listing inventory, pagination and declared totals
- SERP data or backlink data when an MCP server provides it

**Discipline:** do not score yet. Do not classify yet. Just collect.

### 2. OBSERVE: internal metacognition

Audit your own assumptions before recommending anything. Common traps:

- Assuming one page represents the site
- Assuming "low traffic" means "low value"
- Assuming the brand wants what the analyst calls best practice
- Assuming a CMS limitation is unfixable
- Assuming an extraction of 0 words means an empty page (it may be
  JS-rendered)

**Discipline:** for each major recommendation, name the assumption it rests
on. If it would surprise the user, surface it so they can reject it.

### 3. LISTEN: active receptivity

- Read the page's existing copy before recommending a rewrite. The brand
  voice is data.
- Read the SERP for the target query before deciding what page type it
  needs, when SERP data is available.
- Read what the user has already ruled out.

**Discipline:** if a recommendation contradicts the SERP for the same
intent, the SERP wins unless you can explain why this site is the exception.

---

## ANALYZE

### 4. THINK: critical processing

Reduce findings to first principles:

- What is the **page type** and **intent** (informational, commercial,
  transactional, navigational), and does the page serve it?
- Is the page **eligible** at all: indexable, self-canonical, returning 200?
  If not, nothing else matters yet.
- What is the **single highest-leverage constraint**? Often one technical
  defect (noindex, wrong canonical, JS-only content) gates everything else.
- What does **Google's primary-source guidance** say? When community claims
  and Google disagree, defer to Google.

**Discipline:** the highest-leverage constraint goes first in the action
plan, even when it is less interesting than growth work.

### 5. CONNECT: lateral

Combine findings the user would not pair naturally:

- Thin copy on page A × identical inventory with page B → the fix is a
  merge, not a rewrite of A.
- Truncated copy × missing inventory terms → one rewrite closes both.
- Empty extraction × SPA shell detected → the content finding is a symptom
  of a rendering problem.

**Discipline:** a finding that survives connection unchanged deserves
skepticism; it may be a symptom, not a cause.

### 6. CONNECT: system

Wire the validated recommendations into a sequence:

- Which one **unblocks** the most others? Do it first.
- Which ones **depend** on each other? Order them.
- Which can run **in parallel**? Say so.
- Which need **data this project cannot fetch** (rankings, CWV field data,
  backlinks)? Flag the gap instead of guessing.

**Discipline:** the action plan is a dependency graph, not a list.

---

## VALIDATE

### 7. FEEL: human judgement

Pressure-test each recommendation against:

- **User experience.** Would it make the page worse for a reader?
- **Brand voice.** Would it clash with the site's tone?
- **Operator capacity.** Can the team realistically ship it?

**Discipline:** if you cannot state the human cost of a recommendation, you
have not validated it.

### 8. ACCEPT: intellectual humility

- What measurable result would prove the recommendation wrong?
- If the user tried it before and it failed, do not re-recommend it.
- If a constraint cannot move (legal, brand, platform), pivot the
  recommendation instead of repeating it.

**Discipline:** know what result would prove each recommendation wrong, and
let it shape the recommendation. Keep it internal: the report does not carry
a "how to check" or "how would we know this failed" line per item.

---

## ACT

### 9. CREATE: produce the artifact

- A prioritized report with dependencies and measurable outcomes
- Ready-to-paste JSON-LD
- A duplicate list with a remedy per cluster, or a CSV with per-page comments
- The smallest implementation of the highest-leverage fix, not the full plan

**Discipline:** ship the artifact.

### 10. GROW: close the loop

- Name one or two leading indicators the user can watch without re-running
  the analysis (impressions for the merged URL, index coverage).
- Suggest a re-check cadence that fits the site's rate of change.
- State what this analysis **could not measure** so a human closes that
  loop.

**Discipline:** the last paragraph of every report names what the next
review should look for.

---

## When to escalate to the user

- A recommendation rests on an assumption you would rather not own
- Validation flagged a constraint you can see but cannot resolve
- No upstream constraint was found and the recommendation may be premature
