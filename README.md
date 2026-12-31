# Chatbot hỗ trợ IT bằng Agentic RAG

Đồ án khóa học. Xem chi tiết trong `report-rag.html`.

- `langgraph/`: backend agent (Python, LangGraph)
- `agent-chat-ui/`: giao diện chat (Next.js, dựa trên Agent Chat UI, MIT)
- `api/`: API trung gian (Node.js)

```bash
cd langgraph
cp .env.example .env   # điền thông tin của bạn
poetry install
poetry run langgraph dev
```
