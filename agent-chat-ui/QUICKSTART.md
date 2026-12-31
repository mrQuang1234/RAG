# 🚀 Quick Start Guide

## ⚡ 3 Steps to Run

```bash
# 1. Copy environment file
cp .env.example .env

# 2. Edit .env (optional - defaults work for local dev)
# nano .env

# 3. Run with Docker
docker-compose up -d
```

**Done! 🎉** Open http://localhost:3000

---

## 🛠️ Using Makefile (Easier)

```bash
# Build
make build

# Start
make up

# View logs
make logs

# Stop
make down

# Help
make help
```

---

## 📝 Environment Variables (Edit `.env`)

```bash
# Local Development (Default)
NEXT_PUBLIC_API_URL=http://localhost:2024
NEXT_PUBLIC_ASSISTANT_ID=agent

# Production
NEXT_PUBLIC_API_URL=https://your-domain.com/api
LANGGRAPH_API_URL=https://your-agent.us.langgraph.app
LANGSMITH_API_KEY=lsv2_pt_xxxxx
```

---

## 🔍 Verify

```bash
# Check if running
docker ps

# Check logs
docker-compose logs -f

# Test endpoint
curl http://localhost:3000
```

---

## ❓ Troubleshooting

### Port 3000 in use?
```bash
# Use different port
docker-compose -p 3001:3000 up
```

### Need to rebuild?
```bash
make rebuild
# or
docker-compose build --no-cache && docker-compose up -d
```

### Check environment variables
```bash
docker-compose exec agent-chat-ui env | grep NEXT_PUBLIC
```

---

## 📚 Full Documentation

See [DOCKER.md](./DOCKER.md) for detailed guide.
