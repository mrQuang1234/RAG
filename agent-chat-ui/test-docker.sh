#!/bin/bash

echo "🧪 Testing Docker Build..."
echo ""

# Colors
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Check if Docker is running
if ! docker info > /dev/null 2>&1; then
    echo -e "${RED}❌ Docker is not running${NC}"
    exit 1
fi

echo -e "${GREEN}✅ Docker is running${NC}"
echo ""

# Check if .env exists
if [ ! -f .env ]; then
    echo -e "${YELLOW}⚠️  .env not found, copying from .env.example${NC}"
    cp .env.example .env
fi

echo -e "${GREEN}✅ Environment file found${NC}"
echo ""

# Build the image
echo "🔨 Building Docker image..."
docker-compose build --no-cache

if [ $? -eq 0 ]; then
    echo -e "${GREEN}✅ Build successful${NC}"
    echo ""
else
    echo -e "${RED}❌ Build failed${NC}"
    exit 1
fi

# Start the container
echo "🚀 Starting container..."
docker-compose up -d

if [ $? -eq 0 ]; then
    echo -e "${GREEN}✅ Container started${NC}"
    echo ""
else
    echo -e "${RED}❌ Failed to start container${NC}"
    exit 1
fi

# Wait for app to be ready
echo "⏳ Waiting for app to be ready..."
sleep 5

# Test the endpoint
echo "🔍 Testing endpoint..."
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:3000)

if [ "$HTTP_CODE" -eq 200 ]; then
    echo -e "${GREEN}✅ App is running successfully${NC}"
    echo ""
    echo "🎉 All tests passed!"
    echo ""
    echo "📱 App URL: http://localhost:3000"
    echo ""
    echo "Commands:"
    echo "  View logs:    docker-compose logs -f"
    echo "  Stop:         docker-compose down"
    echo "  Restart:      docker-compose restart"
else
    echo -e "${RED}❌ App is not responding (HTTP $HTTP_CODE)${NC}"
    echo ""
    echo "Check logs with: docker-compose logs -f"
    exit 1
fi
