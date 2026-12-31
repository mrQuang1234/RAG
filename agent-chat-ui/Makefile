.PHONY: help build up down logs shell clean restart

# Default target
help:
	@echo "🐳 Agent Chat UI - Docker Commands"
	@echo ""
	@echo "Usage:"
	@echo "  make build       - Build Docker image"
	@echo "  make up          - Start containers"
	@echo "  make down        - Stop containers"
	@echo "  make restart     - Restart containers"
	@echo "  make logs        - View logs"
	@echo "  make shell       - Enter container shell"
	@echo "  make clean       - Remove containers and images"
	@echo "  make rebuild     - Clean build and restart"
	@echo ""

# Build the Docker image
build:
	@echo "🔨 Building Docker image..."
	docker-compose build

# Build without cache
build-no-cache:
	@echo "🔨 Building Docker image (no cache)..."
	docker-compose build --no-cache

# Start containers
up:
	@echo "🚀 Starting containers..."
	docker-compose up -d
	@echo "✅ App running at http://localhost:3000"

# Start containers in foreground
up-fg:
	@echo "🚀 Starting containers (foreground)..."
	docker-compose up

# Stop containers
down:
	@echo "🛑 Stopping containers..."
	docker-compose down

# Restart containers
restart:
	@echo "🔄 Restarting containers..."
	docker-compose restart

# View logs
logs:
	@echo "📋 Viewing logs..."
	docker-compose logs -f agent-chat-ui

# Enter container shell
shell:
	@echo "🐚 Entering container shell..."
	docker-compose exec agent-chat-ui sh

# Clean up
clean:
	@echo "🧹 Cleaning up..."
	docker-compose down -v
	docker rmi agent-chat-ui:latest || true

# Rebuild everything
rebuild: clean build-no-cache up
	@echo "✅ Rebuild complete!"

# Check container status
status:
	@echo "📊 Container status:"
	docker-compose ps

# Show container stats
stats:
	@echo "📈 Container stats:"
	docker stats agent-chat-ui --no-stream
