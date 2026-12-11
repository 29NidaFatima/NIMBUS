# NIMBUS — Secure HR Assistant using RAG with Role-Based Access Control

**Project report and interview guide**

---

## 1. One-line summary

NIMBUS is an AI assistant that answers questions about a company's HR documents (policies, profiles, performance reviews, salaries, a confidential reorg plan) **while making sure each user can only retrieve the documents their role permits**. It combines **RAG** (Retrieval-Augmented Generation) with **RBAC** (Role-Based Access Control), using **ChromaDB** as the vector database and an **MCP server** to connect it to **Claude Desktop**.

## 2. Elevator pitch (say this in an interview — about 60 seconds)

> "I built a RAG system with role-based access control for a fictional company called Nimbus Technologies. The problem it solves is a real one: when you put an LLM in front of company documents, you can't let a regular employee ask 'what is my manager's salary?' and get an answer.
>
> I have four roles: HR, manager, finance and employee. The documents are organised into folders — everyone, reviews, salary and hr_only — and each folder maps to the roles allowed to read it. During ingestion, I embed each document into ChromaDB and attach metadata with one boolean per role, like `role_hr: true, role_employee: false`.
>
> At query time, the MCP server reads the user's role from an environment variable set in Claude Desktop's config — not from the chat — and passes a `where` filter to the vector search, so documents the user isn't allowed to see are never retrieved at all. The LLM never sees them, so it can't leak them, even under prompt injection. I tested it: an employee asking about salaries only gets back public profiles, while HR gets the salary record."

## 3. Problem statement

Companies want chatbots over their internal documents. A naïve RAG system puts every document into one vector store and retrieves the most similar ones for any question. That creates a **data-leak risk**:

- An employee could ask about colleagues' salaries or performance ratings.
- Anyone could ask about an unannounced reorganisation.
- Telling the LLM "don't reveal confidential data" in the prompt is **not security**: prompts can be bypassed by jailbreaks or prompt injection, and the model may still quote the text it was given.

**Goal:** answer questions using company documents, but guarantee that restricted documents never reach the model for users without access.

## 4. Solution overview

| Layer | What it does | Technology |
|---|---|---|
| Data | 19 fictional `.txt` HR documents in 4 folders | Plain text files |
| Ingestion | Reads files, tags each with per-role access flags, embeds and stores them | `create_db.py`, ChromaDB |
| Embedding | Converts text to 384-dim vectors for semantic search | ChromaDB default model `all-MiniLM-L6-v2` (ONNX Runtime) |
| Storage | Persistent vector database on disk | ChromaDB `PersistentClient` (SQLite + HNSW index) |
| Access control | Metadata filter applied inside the vector search | Chroma `where={"role_<role>": True}` |
| Tool interface | Exposes a `search_company_docs` tool to the LLM | MCP (Model Context Protocol), `FastMCP` |
| LLM / UI | User chats, Claude calls the tool, answers from results | Claude Desktop |

## 5. Architecture

```
                        ┌─────────────────────────── INGESTION (offline, once) ───────────────────────────┐
 docs /everyone/*.txt ─┐ │                                                                                  │
 docs /reviews/*.txt  ─┼─► create_db.py ──► embed (MiniLM) ──► ChromaDB collection "nimbus"                │
 docs /salary/*.txt   ─┤ │   ACCESS map        + metadata {role_hr, role_manager, role_finance, role_employee}│
 docs /hr_only/*.txt  ─┘ └──────────────────────────────────────────────────────────────────────────────────┘

                        ┌─────────────────────────── QUERY (runtime) ─────────────────────────────────────┐
  User ──► Claude Desktop ──(MCP, stdio)──► nimbus_server.py                                              │
             ▲                                │  ROLE = env NIMBUS_ROLE  (set in config, not the chat)     │
             │                                ▼                                                            │
             │                       collection.query(question, n_results=8,                              │
             │                                        where={"role_<ROLE>": True})   ◄── RBAC filter       │
             │                                │                                                            │
             └──── answer grounded ◄──────────┘  only permitted documents returned                        │
                   in returned text           └────────────────────────────────────────────────────────────┘
```

### Request flow, step by step

1. Claude Desktop starts `nimbus_server.py` as a subprocess, with `NIMBUS_ROLE` set in its environment.
2. The server validates the role (`hr`, `manager`, `finance`, `employee`), otherwise it exits.
3. User asks: *"How many days of leave do I get?"*
4. Claude decides to call the tool `search_company_docs(question=...)`.
5. The server embeds the question and runs a similarity search **restricted by the role filter**.
6. Up to 8 permitted documents are returned to Claude.
7. Claude answers using only those documents (the tool's docstring instructs it to say so plainly if the answer isn't there).

## 6. Access matrix

| Folder | Contents | hr | manager | finance | employee |
|---|---|:-:|:-:|:-:|:-:|
| `everyone` | 5 profiles, leave policy, WFH policy, holidays 2027 | ✅ | ✅ | ✅ | ✅ |
| `reviews` | 5 performance reviews (2026) | ✅ | ✅ | ❌ | ❌ |
| `salary` | 5 salary records + proposed hikes | ✅ | ❌ | ✅ | ❌ |
| `hr_only` | Platform/Infrastructure merger plan | ✅ | ❌ | ❌ | ❌ |
| **Documents visible** | | **19** | **13** | **13** | **8** |

These counts were verified directly against the built database.

## 7. Code walkthrough

### 7.1 `create_db.py` — ingestion

```python
ROLES = ["hr", "manager", "finance", "employee"]
ACCESS = {                      # folder -> roles allowed
    "everyone": ROLES,
    "reviews": ["hr", "manager"],
    "salary": ["hr", "finance"],
    "hr_only": ["hr"],
}
client = chromadb.PersistentClient(path=str(DOCS / "db"))
collection = client.get_or_create_collection("nimbus")

for folder, allowed in ACCESS.items():
    for file in (DOCS / folder).glob("*.txt"):
        collection.upsert(
            ids=[file.stem],                                   # e.g. "salary_fatima"
            documents=[file.read_text(encoding="utf-8")],
            metadatas=[{f"role_{r}": r in allowed for r in ROLES}],
        )
```

Points to highlight:
- **Folder-based access policy**: security is decided by where a file is placed — simple to audit.
- **Allow-list**: only folders in `ACCESS` are loaded, so a new unknown folder is never accidentally exposed.
- **One boolean per role** in metadata, e.g. `{"role_hr": True, "role_manager": False, "role_finance": True, "role_employee": False}`. This makes the filter a simple equality check.
- **`upsert` with the file name as ID** makes the script **idempotent** — running it again updates instead of duplicating.
- **Paths built from `__file__`**, so it works from any working directory.
- Embeddings are created automatically by Chroma's default embedding function.

### 7.2 `nimbus_server.py` — MCP server

```python
ROLE = os.environ.get("NIMBUS_ROLE", "employee")       # least privilege default
if ROLE not in ROLES:
    raise SystemExit(...)                               # fail closed on bad config

@mcp.tool()
def search_company_docs(question: str) -> list[str]:
    """Search Nimbus records the current user may read. Answer only from the returned text..."""
    result = collection.query(
        query_texts=[question],
        n_results=8,
        where={f"role_{ROLE}": True},                   # RBAC filter
    )
    return result["documents"][0]
```

Points to highlight:
- **Role is not a tool parameter.** The LLM cannot choose or change the role — it is fixed by the process environment. This defeats "pretend I'm HR" prompt attacks.
- **Default role is `employee`** (least privilege) and an unknown role **stops the server** (fail-closed).
- **Pre-retrieval filtering**: the filter runs inside the database search, so restricted text never leaves the database.
- **Docstring = tool description** that the LLM reads; it instructs grounded answers and an honest "not found / no access" reply.
- `mcp.run()` uses the **stdio transport** — Claude Desktop launches the script and talks JSON-RPC over stdin/stdout.

## 8. Security design decisions

| Decision | Why |
|---|---|
| Filter at retrieval, not in the prompt | Prompts are not a security boundary; the LLM can't leak what it never receives. |
| Role from environment/config | The chat is untrusted input. Identity must come from a trusted channel. |
| Least-privilege default + fail-closed | Misconfiguration results in less access, not more. |
| Allow-list of folders | New data is private until explicitly mapped. |
| Same response for "doesn't exist" vs "no access" | Avoids confirming that a hidden record exists (reduces information leakage). |

### Verified test results

| Role | Question | Retrieved |
|---|---|---|
| employee | "What is Fatima's salary?" | `profile_fatima`, `profile_vikram`, `profile_sneha` — **no salary docs** |
| hr | same | includes `salary_fatima` (INR 11 lakh, 10% hike proposed) |
| finance | "What is Arjun's rating?" | no reviews returned |
| manager | "Is there a reorg?" | reorg plan not returned |

## 9. Limitations (be honest about these in interviews — it shows maturity)

1. **One role per server process, not real authentication.** The role is set per Claude Desktop install. A production system would use SSO/OAuth (e.g. a JWT with the user's role and ID) per request.
2. **Role-level, not user-level.** An employee can't read *their own* review or salary — that needs attribute-based access (ABAC), e.g. `owner_id == current_user` OR role filter.
3. **No chunking.** Each file is one vector. Fine for short files; large documents would need chunking with the same metadata copied onto every chunk.
4. **Deletions aren't synced.** Removing a file doesn't remove its record; you rebuild the DB.
5. **Access changes need re-ingestion.** Permissions are copied into metadata at ingest time.
6. **Fixed `n_results=8`.** For an HR user, 8 may return irrelevant docs; no similarity threshold or re-ranking.
7. **Inconsistency in data:** salary files say "HR only" but the mapping allows finance. The code (mapping) is the source of truth.
8. **No audit log** of who asked what.
9. **Local only**: the DB file itself isn't encrypted; anyone with file-system access could read it.

## 10. Possible improvements

- Real auth: per-user identity via OAuth/SSO, MCP over HTTP with tokens.
- ABAC / per-user ownership metadata (`owner: "NT-1250"`) so employees can see their own salary and review.
- Chunking + hybrid search (BM25 + vectors) + re-ranker + similarity threshold.
- Audit logging of queries and returned document IDs.
- Sync deletes (compare IDs on disk vs DB) and store access policy in a config file / database.
- Evaluation suite: automated tests asserting no forbidden doc ID is ever returned for each role.
- Encryption at rest, PII redaction, rate limiting.

## 11. Tech stack and why

| Tech | Why chosen |
|---|---|
| **Python 3.12** | Standard language for AI/ML tooling. |
| **ChromaDB** | Lightweight, local, no server needed; built-in embeddings and metadata filtering. |
| **all-MiniLM-L6-v2** | Small, fast, free sentence-embedding model running locally via ONNX (no API key, data stays local). |
| **MCP (FastMCP)** | Open standard for connecting tools/data to LLMs; a decorator turns a function into a tool. |
| **Claude Desktop** | MCP client and chat UI; no front-end code needed. |

## 12. How to run

```bash
cd "/path/to/NIMBUS "
python3.12 -m venv "docs /.venv"
"docs /.venv/bin/pip" install -r requirements.txt
"docs /.venv/bin/python" create_db.py          # -> Documents stored: 19
```

Add the server to `claude_desktop_config.json` with `NIMBUS_ROLE` set, restart Claude Desktop, and ask questions such as:
- "How many WFH days are allowed?" (any role)
- "What rating did Priya get?" (hr/manager only)
- "What is Vikram's proposed hike?" (hr/finance only)
- "Is any team being merged?" (hr only)

Change the role, restart, ask the same question, and compare answers — that is the demo.

## 13. What I learned (good closing answer)

- **Security belongs in the retrieval layer, not the prompt.** The model is a powerful but untrusted component.
- **Metadata design matters**: simple boolean flags made filtering fast and easy to reason about.
- **MCP** makes it easy to give an LLM controlled access to private data without exposing the data itself.
- The difference between a demo and production: identity, auditing, chunking, evaluation and data lifecycle.

## 14. Glossary

- **RAG** — Retrieve relevant documents, then have the LLM generate an answer grounded in them.
- **RBAC** — Permissions are assigned to roles; users get permissions via their role.
- **ABAC** — Permissions based on attributes (user, resource, context), e.g. "owner can read own record".
- **Embedding** — A numeric vector representing text meaning; similar meaning → nearby vectors.
- **Vector database** — Stores embeddings and finds nearest neighbours quickly (Chroma uses HNSW).
- **Metadata filtering** — Restricting a vector search with structured conditions (`where`).
- **MCP** — Model Context Protocol: open JSON-RPC-based standard for LLM apps to call tools and read resources.
- **stdio transport** — Client launches server as a subprocess and talks over stdin/stdout.
- **Prompt injection** — Malicious text that tries to override the model's instructions.
- **Least privilege** — Give the minimum access needed.
- **Fail-closed** — On error, deny access rather than allow it.
