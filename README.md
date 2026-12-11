# NIMBUS — RAG with Role-Based Access Control

A secure HR assistant that answers questions from company documents **while making sure each user can only retrieve the documents their role is allowed to see**.

It combines **RAG** (Retrieval-Augmented Generation) with **RBAC** (Role-Based Access Control), using **ChromaDB** as the vector database and an **MCP server** that plugs into **Claude Desktop**.

> All data belongs to *Nimbus Technologies*, a fictional company. Every document is marked `FICTIONAL DEMO DATA`.

---

## Why this project

A typical RAG chatbot puts every document into one index. Then anyone can ask *"What is my manager's salary?"* and the LLM will answer. Telling the model "don't reveal confidential data" is not security, because prompts can be bypassed.

NIMBUS enforces access **inside the database query**. Documents a user isn't allowed to see are never retrieved, so the LLM never receives them and cannot leak them, even under prompt injection.

## How it works

```
                  INGESTION (create_db.py)
docs /<folder>/*.txt ──► embed (all-MiniLM-L6-v2) ──► ChromaDB collection "nimbus"
                         + metadata {role_hr, role_manager, role_finance, role_employee}

                  QUERY (nimbus_server.py)
User ─► Claude Desktop ─(MCP / stdio)─► search_company_docs(question)
                                          │ ROLE = NIMBUS_ROLE env var (set in config, not chat)
                                          ▼
                         collection.query(..., where={"role_<ROLE>": True})  ◄─ RBAC filter
                                          │
          answer grounded in ◄────────────┘ only permitted documents
          permitted documents
```

1. `create_db.py` reads each `.txt` file, tags it with one boolean per role based on its folder, and upserts it into ChromaDB.
2. Claude Desktop launches `nimbus_server.py` with the user's role in the `NIMBUS_ROLE` environment variable.
3. When the user asks a question, Claude calls the `search_company_docs` tool.
4. The tool runs a similarity search **filtered by role** and returns up to 8 permitted documents.
5. Claude answers using only those documents.

## Access matrix

| Folder | Contents | hr | manager | finance | employee |
|---|---|:-:|:-:|:-:|:-:|
| `everyone` | Employee profiles, leave policy, WFH policy, 2027 holidays | ✅ | ✅ | ✅ | ✅ |
| `reviews` | 2026 performance reviews | ✅ | ✅ | ❌ | ❌ |
| `salary` | Salary records and proposed hikes | ✅ | ❌ | ✅ | ❌ |
| `hr_only` | Confidential team merger plan | ✅ | ❌ | ❌ | ❌ |
| **Documents visible** | | **19** | **13** | **13** | **8** |

## Security design

- **Filter at retrieval, not in the prompt.** Restricted text never leaves the database.
- **Role comes from configuration, never from the chat.** The role is not a tool argument, so "pretend I'm HR" does nothing.
- **Least privilege by default.** A missing role falls back to `employee`.
- **Fail-closed.** An unknown role stops the server.
- **Allow-list of folders.** Only folders mapped in `ACCESS` are loaded.

## Tech stack

| Component | Technology |
|---|---|
| Language | Python 3.12 |
| Vector database | ChromaDB (persistent, local) |
| Embeddings | `all-MiniLM-L6-v2` via ONNX Runtime (Chroma default, runs locally) |
| Tool server | MCP Python SDK (`FastMCP`), stdio transport |
| LLM + chat UI | Claude Desktop |

## Project structure

```
NIMBUS /
├── create_db.py              # Ingest documents into ChromaDB with role metadata
├── nimbus_server.py          # MCP server exposing the role-filtered search tool
├── requirements.txt
├── PROJECT_REPORT.md         # Detailed write-up: design, code walkthrough, limitations
├── NIMBUS_Interview_QA.pdf   # 105 technical Q&A about the project
├── CLAUDE.md                 # Guidance for Claude Code
└── docs /                    # Note: folder name has a trailing space
    ├── everyone/
    ├── reviews/
    ├── salary/
    └── hr_only/
```

## Getting started

**1. Install**

```bash
git clone https://github.com/29NidaFatima/NIMBUS.git
cd NIMBUS
python3.12 -m venv "docs /.venv"
"docs /.venv/bin/pip" install -r requirements.txt
```

**2. Build the vector database**

```bash
"docs /.venv/bin/python" create_db.py
# Documents stored: 19
```

The first run downloads the embedding model (about 80 MB).

**3. Connect to Claude Desktop**

Add this to `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS), using absolute paths:

```json
{
  "mcpServers": {
    "nimbus": {
      "command": "/ABSOLUTE/PATH/TO/NIMBUS/docs /.venv/bin/python",
      "args": ["/ABSOLUTE/PATH/TO/NIMBUS/nimbus_server.py"],
      "env": { "NIMBUS_ROLE": "employee" }
    }
  }
}
```

Set `NIMBUS_ROLE` to `hr`, `manager`, `finance` or `employee`, then restart Claude Desktop.

## Try it

Ask the same questions under different roles and compare the answers:

| Question | hr | manager | finance | employee |
|---|:-:|:-:|:-:|:-:|
| "How many work-from-home days are allowed?" | ✅ | ✅ | ✅ | ✅ |
| "What rating did Priya get in 2026?" | ✅ | ✅ | ❌ | ❌ |
| "What is Vikram's proposed salary hike?" | ✅ | ❌ | ✅ | ❌ |
| "Is any team being merged?" | ✅ | ❌ | ❌ | ❌ |

When access is missing, Claude replies that it can't find the information, without confirming whether the record exists.

## Limitations and next steps

- One role per server process. Production would use per-user authentication (OAuth/SSO) on a remote MCP server.
- Access is role-level only. Employees can't see their own salary or review; attribute-based access (`owner_id`) would fix that.
- Each file is stored as one vector (no chunking). Larger documents need chunking.
- Deleted files stay in the database until it is rebuilt.
- No audit logging yet.

See [PROJECT_REPORT.md](PROJECT_REPORT.md) for the full design discussion.
