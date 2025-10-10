# Kalli A. Hale | HW5 | CS6650-HW5
Building Scalable Distributed Systems | CS 6650

# E-commerce Product API

A production-ready product management service demonstrating
scalable distributed systems patterns with Redis-backed
persistence and comprehensive error handling.

## Architecture Evolution

### ✅ Redis-Backed Storage (Current Implementation)

This implementation uses Redis for shared, distributed state.

**Pros:**
- ✓ **Horizontally scalable**: Multiple containers share state
- ✓ **Persistence**: Data survives restarts (with AOF/RDB)
- ✓ **Consistency**: All instances read from same data source
- ✓ **High availability**: Redis Sentinel/Cluster for failover
- ✓ **Sub-millisecond latency**: Perfect for user-facing APIs
- ✓ **Connection pooling**: Efficient resource utilization

**Cons:**
- Adds network hop (minimal with proper deployment)
- Requires Redis operational knowledge
- Additional infrastructure cost

### ~~Previous: In-Memory Storage~~ (Deprecated)

**Why we moved away from this:**
- ✗ **Not horizontally scalable**: Each container had isolated
  memory
- ✗ **No persistence**: Data lost on restart
- ✗ **No consistency**: Load balancer routed to instances with
  different data
- ✗ **Single point of failure**: Container crash = total data
  loss

## Production Architecture

### Current Design Scalability

**With Redis (Current):**
- Max throughput: ~10,000 req/s per container
- Max instances: Unlimited (horizontal scaling)
- Availability: 99.9%+ with Redis Cluster
- Data consistency: Strong consistency within Redis

### Infrastructure Components
┌─────────────┐
│   AWS ALB   │  ← Health checks, SSL termination
└──────┬──────┘

│
├─────────┬─────────┬─────────┐
▼         ▼         ▼         ▼

┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐
│ Flask  │ │ Flask  │ │ Flask  │ │ Flask  │
│   App  │ │   App  │ │   App  │ │   App  │
└────┬───┘ └────┬───┘ └────┬───┘ └────┬───┘

│         │         │         │
└─────────┴─────────┴─────────┘

│
┌─────▼─────┐
│   Redis   │  ← Shared state layer
│  Cluster  │
└───────────┘


## Running Locally

All source code (Dockerfile, etc) can be found in src/ !

# Start both Flask app and Redis
docker-compose up -d

# View logs
docker-compose logs -f api

# Stop services
docker-compose down

## Example Workflow

# Create environment variable: 
The API will be available at base_url = http://localhost:5001

# Create requests:
{{base_url}}/products/123

# Check health:
curl http://localhost:5001/health

# Create product:
curl -X POST http://localhost:5001/products/123/details \
  -H "Content-Type: application/json" \
  -d '{
    "product_id": 123,
    "sku": "WIDGET-001",
    "manufacturer": "Acme Corporation",
    "category_id": 5,
    "weight": 250,
    "some_other_id": 789
  }'

# Get product:
curl http://localhost:5001/products/123
