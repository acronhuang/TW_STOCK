# Findings

- 正式機 `.166` 的 FastAPI 在 `127.0.0.1:8888`，目前沒有 API 認證。
- `stockrag.docs` 有 11,695 個 1024 維 chunks；既有 RAG 是 Numpy cosine、bigram、RRF、時間衰減。
- dashboard 對 RAG 有 `st.cache_resource` 快取；Dify 必須透過新的唯讀 API 保留相同排序語意。
- `.166` 沒有 Docker/containerd/Nginx；Dify 應在獨立主機，對 `.166` 使用受限 TLS proxy。
