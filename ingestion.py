import os
import psycopg2
from llama_parse import LlamaParse
from sentence_transformers import SentenceTransformer

# 1. Connect to Neon Serverless Postgres
conn = psycopg2.connect(os.environ.get("NEON_DATABASE_URL"))
cursor = conn.cursor()

cursor.execute("CREATE EXTENSION IF NOT EXISTS vector;")
cursor.execute('''
    CREATE TABLE IF NOT EXISTS contract_chunks (
        id bigserial primary key,
        contract_name text,
        chunk_text text,
        embedding vector(384)
    );
''')
conn.commit()

# 2. Initialize Embeddings and Parser
embed_model = SentenceTransformer("all-MiniLM-L6-v2")
parser = LlamaParse(api_key=os.environ.get("LLAMA_CLOUD_API_KEY"), result_type="markdown")

# Target the Golden Dataset PDFs in your data folder
documents = parser.load_data("data/master_service_agreement.pdf")

# 3. Chunk and Insert into Neon
for doc in documents:
    chunks = doc.text.split("\n\n")
    for chunk in chunks:
        if len(chunk.strip()) < 50:
            continue
        vector = embed_model.encode(chunk).tolist()
        cursor.execute(
            "INSERT INTO contract_chunks (contract_name, chunk_text, embedding) VALUES (%s, %s, %s)",
            ("master_service_agreement", chunk, vector)
        )

conn.commit()
cursor.close()
conn.close()
print("Ingestion to Neon complete. Vector database populated.")
