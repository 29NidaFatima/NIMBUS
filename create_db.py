from pathlib import Path
import chromadb

HERE = Path(__file__).parent
DOCS = HERE / "docs "  # document folders and the db live here (note the trailing space)
ROLES = ["hr", "manager", "finance", "employee"]
ACCESS = {  # folder -> roles allowed to read it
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
            ids=[file.stem],
            documents=[file.read_text(encoding="utf-8")],
            metadatas=[{f"role_{r}": r in allowed for r in ROLES}],
        )

print("Documents stored:", collection.count())