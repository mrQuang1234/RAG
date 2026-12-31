# 🐳 Docker Deployment Guide

## 📋 Prerequisites

- Docker Engine 20.10+
- Docker Compose 2.0+
- 2GB RAM minimum

---

## 🚀 Quick Start

### Option 1: Using Docker Compose (Recommended)

```bash
# 1. Copy environment file
cp .env.example .env

# 2. Edit .env with your settings
nano .env

# 3. Build and run
docker-compose up -d

# 4. Check logs
docker-compose logs -f agent-chat-ui

# 5. Access the app
# Open http://localhost:3000
```

### Option 2: Using Docker CLI

```bash
# Build the image
docker build -t agent-chat-ui:latest \
  --build-arg NEXT_PUBLIC_API_URL=http://localhost:2024 \
  --build-arg NEXT_PUBLIC_ASSISTANT_ID=agent \
  .

# Run the container
docker run -d \
  --name agent-chat-ui \
  -p 3000:3000 \
  -e LANGGRAPH_API_URL=http://langgraph-server:2024 \
  -e LANGSMITH_API_KEY=your_api_key_here \
  agent-chat-ui:latest

# Check logs
docker logs -f agent-chat-ui
```

---

## ⚙️ Environment Variables

### Build-time Variables (NEXT_PUBLIC_*)

These are embedded in the built application:

| Variable | Description | Default | Required |
|----------|-------------|---------|----------|
| `NEXT_PUBLIC_API_URL` | LangGraph API endpoint | `http://localhost:2024` | Yes |
| `NEXT_PUBLIC_ASSISTANT_ID` | Graph/Assistant ID | `agent` | Yes |
| `NEXT_PUBLIC_AUTH_SCHEME` | Auth scheme | Empty | No |

### Runtime Variables (Server-side)

These are used by the API proxy:

| Variable | Description | Required |
|----------|-------------|----------|
| `LANGGRAPH_API_URL` | Backend LangGraph server URL | Yes (production) |
| `LANGSMITH_API_KEY` | LangSmith API key | Yes (production) |

---

## 🔧 Configuration Examples

### Development (Local LangGraph)

```bash
# .env
NEXT_PUBLIC_API_URL=http://localhost:2024
NEXT_PUBLIC_ASSISTANT_ID=agent
NEXT_PUBLIC_AUTH_SCHEME=
```

### Production (Deployed LangGraph)

```bash
# .env
NEXT_PUBLIC_API_URL=https://your-domain.com/api
NEXT_PUBLIC_ASSISTANT_ID=agent
NEXT_PUBLIC_AUTH_SCHEME=

# Server-side only
LANGGRAPH_API_URL=https://your-agent.us.langgraph.app
LANGSMITH_API_KEY=lsv2_pt_xxxxx
```

---

## 🛠️ Common Commands

### Build

```bash
# Build with cache
docker-compose build

# Build without cache
docker-compose build --no-cache

# Build specific platform (for ARM/M1 Macs)
docker build --platform linux/amd64 -t agent-chat-ui:latest .
```

### Run

```bash
# Start in background
docker-compose up -d

# Start in foreground (see logs)
docker-compose up

# Restart
docker-compose restart

# Stop
docker-compose down

# Stop and remove volumes
docker-compose down -v
```

### Logs

```bash
# View logs
docker-compose logs agent-chat-ui

# Follow logs
docker-compose logs -f agent-chat-ui

# Last 100 lines
docker-compose logs --tail=100 agent-chat-ui
```

### Shell Access

```bash
# Enter container
docker-compose exec agent-chat-ui sh

# Check processes
docker-compose exec agent-chat-ui ps aux

# Check env vars
docker-compose exec agent-chat-ui env
```

---

## 🐛 Troubleshooting

### Issue: Port 3000 already in use

```bash
# Find process using port 3000
lsof -i :3000   # Mac/Linux
netstat -ano | findstr :3000  # Windows

# Use different port
docker-compose run -p 3001:3000 agent-chat-ui
```

### Issue: Build fails with ENOENT

```bash
# Clean pnpm cache
rm -rf node_modules .next
pnpm install

# Rebuild Docker image
docker-compose build --no-cache
```

### Issue: Cannot connect to LangGraph server

```bash
# Check if LangGraph is accessible from container
docker-compose exec agent-chat-ui wget -O- http://langgraph-server:2024/info

# Check network
docker network inspect example-network
```

### Issue: Environment variables not working

```bash
# Rebuild with new build args
docker-compose build --no-cache

# Verify env vars in container
docker-compose exec agent-chat-ui env | grep NEXT_PUBLIC
```

---

## 📊 Health Checks

Add to `docker-compose.yml`:

```yaml
services:
  agent-chat-ui:
    healthcheck:
      test: ["CMD", "wget", "--quiet", "--tries=1", "--spider", "http://localhost:3000"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 40s
```

---

## 🔒 Security Best Practices

1. **Never commit `.env` file**
   ```bash
   echo ".env" >> .gitignore
   ```

2. **Use secrets management in production**
   ```bash
   # Docker Swarm
   docker secret create langsmith_api_key langsmith_key.txt
   
   # Kubernetes
   kubectl create secret generic agent-chat-secrets \
     --from-literal=langsmith-api-key=lsv2_pt_xxxxx
   ```

3. **Run as non-root user** (already configured in Dockerfile)

4. **Limit container resources**
   ```yaml
   services:
     agent-chat-ui:
       deploy:
         resources:
           limits:
             cpus: '1'
             memory: 512M
   ```

---

## 📦 Multi-Platform Build

For deploying to different architectures:

```bash
# Setup buildx
docker buildx create --use

# Build for multiple platforms
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  --build-arg NEXT_PUBLIC_API_URL=http://localhost:2024 \
  --build-arg NEXT_PUBLIC_ASSISTANT_ID=agent \
  -t agent-chat-ui:latest \
  --push \
  .
```

---

## 🚢 Production Deployment

### With Docker Swarm

```bash
# Initialize swarm
docker swarm init

# Deploy stack
docker stack deploy -c docker-compose.yml example-stack

# Check services
docker service ls

# Scale service
docker service scale example-stack_agent-chat-ui=3
```

### With Kubernetes

```bash
# Generate K8s manifests
kompose convert -f docker-compose.yml

# Apply to cluster
kubectl apply -f .
```

---

## 📈 Monitoring

### View container stats

```bash
# Real-time stats
docker stats agent-chat-ui

# One-time stats
docker stats --no-stream agent-chat-ui
```

### Export logs

```bash
# Export to file
docker-compose logs agent-chat-ui > logs.txt

# Export with timestamps
docker-compose logs -t agent-chat-ui > logs_with_time.txt
```

---

## 🎯 Performance Optimization

### Enable Next.js SWC minification (already enabled)

### Use CDN for static assets

### Enable gzip compression (handled by Next.js)

### Add caching headers in nginx reverse proxy

```nginx
location / {
    proxy_pass http://agent-chat-ui:3000;
    proxy_cache_valid 200 1h;
    add_header X-Cache-Status $upstream_cache_status;
}
```

---

## 📚 Additional Resources

- [Next.js Docker Documentation](https://nextjs.org/docs/deployment#docker-image)
- [Docker Best Practices](https://docs.docker.com/develop/dev-best-practices/)
- [LangGraph Documentation](https://langchain-ai.github.io/langgraph/)

---

## 💬 Support

For issues or questions:
1. Check logs: `docker-compose logs -f`
2. Check container health: `docker ps`
3. Review environment variables: `docker-compose exec agent-chat-ui env`
