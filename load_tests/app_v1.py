from flask import Flask, request, jsonify
from typing import Dict, Any
import os
import json
import redis
import logging

# ♡ Structured logging is essential for distributed systems - 
# it helps with debugging across multiple instances and 
# integrates beautifully with tools like CloudWatch or ELK
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = Flask(__name__)

# ♡ Redis connection with retry logic
def get_redis_client():
    """Create Redis client with connection retry
    
    Why Redis? In distributed systems, we need fast, shared 
    state. Redis provides:
    - Sub-millisecond latency (critical for user-facing 
      services)
    - Automatic failover with Redis Sentinel/Cluster
    - Simple key-value semantics that scale horizontally
    """
    try:
        # ♡ Environment-based config follows 12-factor app 
        # principles - same code, different behavior per 
        # environment (dev/staging/prod)
        client = redis.Redis(
            host=os.environ.get('REDIS_HOST', 'localhost'),
            port=int(os.environ.get('REDIS_PORT', 6379)),
            db=0,
            decode_responses=True,  # Auto-decode bytes to str
            socket_connect_timeout=5,  # Fail fast pattern
            socket_timeout=5,  # Prevents hanging on slow I/O
            retry_on_timeout=True  # Retry transient failures
        )
        # ♡ Eager validation - fail at startup, not on first 
        # request when users are waiting
        client.ping()
        logger.info("Successfully connected to Redis")
        return client
    except redis.ConnectionError as e:
        logger.error(f"Failed to connect to Redis: {e}")
        # ♡ Fail fast principle: if we can't reach our data 
        # store, don't pretend we're healthy
        raise

# ♡ Initialize once at module load - reusing connections is 
# crucial for performance (connection pooling under the hood)
redis_client = get_redis_client()


def validate_product_data(data: Dict[str, Any]) -> tuple[bool, str]:
    """Validate product data according to OpenAPI spec
    
    Defense in depth: never trust input, even from internal 
    services. This prevents cascading failures and data 
    corruption across your system.
    """
    if not data:
        return False, "No data provided"
    
    # ♡ Explicit is better than implicit - declare your 
    # contract clearly so failures are obvious
    required_fields = [
        'product_id', 
        'sku', 
        'manufacturer', 
        'category_id', 
        'weight', 
        'some_other_id'
    ]
    
    for field in required_fields:
        if field not in data:
            return False, f"Missing required field: {field}"
    
    # ♡ Validate product_id
    # Type coercion + range checking prevents SQL 
    # injection-style attacks and ensures data consistency 
    # across service boundaries
    try:
        product_id = int(data['product_id'])
        if product_id < 1:
            return False, "product_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "product_id must be a valid integer"
    
    # ♡ String length validation prevents resource exhaustion 
    # attacks (imagine storing a 1GB "sku" in memory across 
    # 1000 instances)
    if not isinstance(data['sku'], str) or not (
        1 <= len(data['sku']) <= 100
    ):
        return False, "sku must be a string between 1 and 100 characters"
    
    if not isinstance(data['manufacturer'], str) or not (
        1 <= len(data['manufacturer']) <= 200
    ):
        return False, "manufacturer must be a string between 1 and 200 characters"
    
    # ♡ Validate category_id
    try:
        category_id = int(data['category_id'])
        if category_id < 1:
            return False, "category_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "category_id must be a valid integer"
    
    # ♡ Weight can be zero (valid business case: digital 
    # products, vouchers, etc.)
    try:
        weight = int(data['weight'])
        if weight < 0:
            return False, "weight must be a non-negative integer"
    except (ValueError, TypeError):
        return False, "weight must be a valid integer"
    
    # ♡ Validate some_other_id
    try:
        some_other_id = int(data['some_other_id'])
        if some_other_id < 1:
            return False, "some_other_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "some_other_id must be a valid integer"
    
    return True, ""


@app.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint for AWS load balancer
    
    Critical for zero-downtime deployments! ALB/ELB uses 
    this to:
    - Remove unhealthy instances from rotation
    - Wait for new instances to be ready before sending 
      traffic
    - Enable auto-scaling decisions based on instance health
    """
    try:
        # ♡ Check dependencies, not just "is the process 
        # alive?" A running service with dead dependencies is 
        # worse than a dead service
        redis_client.ping()
        return jsonify({
            "status": "healthy", 
            "redis": "connected"
        }), 200
    except redis.ConnectionError:
        # ♡ 503 tells the load balancer "don't send me 
        # traffic right now"
        return jsonify({
            "status": "unhealthy", 
            "redis": "disconnected"
        }), 503


@app.route('/products/<int:productId>', methods=['GET'])
def get_product(productId: int):
    """
    GET /products/{productId}
    Retrieve a product's details using its unique identifier
    
    RESTful pattern: GET is idempotent and cacheable - 
    critical for scalability
    """
    logger.info(f"GET request for product {productId}")
    
    # ♡ Validate early, return early - save expensive 
    # operations for valid requests
    if productId < 1:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid product ID",
            "details": "Product ID must be a positive integer"
        }), 400
    
    try:
        # ♡ Key naming convention (product:{id}) prevents 
        # collisions and aids debugging. In production, 
        # consider adding a version prefix: v1:product:{id}
        product_json = redis_client.get(
            f"product:{productId}"
        )
        
        if not product_json:
            logger.info(f"Product {productId} not found")
            # ♡ 404 vs 400: "the request was fine, but the 
            # resource doesn't exist" - helps clients 
            # distinguish between client errors and missing data
            return jsonify({
                "error": "NOT_FOUND",
                "message": "Product not found",
                "details": f"Product with ID {productId} does not exist"
            }), 404
        
        # ♡ Deserialize only after confirming data exists - 
        # small optimization, big impact at scale
        product = json.loads(product_json)
        logger.info(
            f"Successfully retrieved product {productId}"
        )
        return jsonify(product), 200
        
    except redis.ConnectionError as e:
        logger.error(f"Redis connection error: {e}")
        # ♡ 503 SERVICE_UNAVAILABLE triggers retry logic in 
        # well-behaved clients and prevents cascading failures 
        # by signaling "try again later"
        return jsonify({
            "error": "SERVICE_UNAVAILABLE",
            "message": "Database connection error",
            "details": "Unable to connect to data store"
        }), 503
    except json.JSONDecodeError as e:
        # ♡ Data corruption is a 500 because it's OUR fault, 
        # not the client's. In production, this should trigger 
        # alerts for investigation
        logger.error(
            f"JSON decode error for product {productId}: {e}"
        )
        return jsonify({
            "error": "INTERNAL_SERVER_ERROR",
            "message": "Data corruption detected"
        }), 500


@app.route('/products/<int:productId>/details', methods=['POST'])
def add_product_details(productId: int):
    """
    POST /products/{productId}/details
    Add or update detailed information for a specific product
    
    Idempotent by design: same payload = same result, 
    enabling safe retries
    """
    logger.info(f"POST request for product {productId}")
    
    # ♡ Path parameter validation
    if productId < 1:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid product ID",
            "details": "Product ID must be a positive integer"
        }), 400
    
    # ♡ Gracefully handle malformed JSON - don't let bad 
    # input crash your service
    try:
        data = request.get_json()
    except Exception:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid JSON format",
            "details": "Request body must be valid JSON"
        }), 400
    
    # ♡ Separation of concerns: validation logic is isolated 
    # for testability
    is_valid, error_message = validate_product_data(data)
    if not is_valid:
        logger.warning(
            f"Validation failed for product {productId}: "
            f"{error_message}"
        )
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "The provided input data is invalid",
            "details": error_message
        }), 400
    
    # ♡ Consistency check: prevents confusing bugs where path 
    # and body diverge. This is particularly important in 
    # distributed systems with eventual consistency
    if int(data['product_id']) != productId:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Product ID mismatch",
            "details": f"Product ID in URL ({productId}) does not match product_id in body ({data['product_id']})"
        }), 400
    
    try:
        # ♡ Explicit type casting creates a clean, predictable 
        # data contract. Prevents issues like "123" (string) 
        # vs 123 (int) causing downstream failures
        product = {
            "product_id": int(data['product_id']),
            "sku": str(data['sku']),
            "manufacturer": str(data['manufacturer']),
            "category_id": int(data['category_id']),
            "weight": int(data['weight']),
            "some_other_id": int(data['some_other_id'])
        }
        
        # ♡ Write to Redis - in production, consider adding 
        # TTL for cache invalidation or using Redis Streams 
        # for event-driven architectures
        redis_client.set(
            f"product:{productId}", 
            json.dumps(product)
        )
        logger.info(f"Successfully saved product {productId}")
        
        # ♡ 204 No Content: "Success! Nothing more to say."
        # More efficient than 200 with a body - reduces 
        # network overhead at scale
        return '', 204
        
    except redis.ConnectionError as e:
        logger.error(f"Redis connection error: {e}")
        return jsonify({
            "error": "SERVICE_UNAVAILABLE",
            "message": "Database connection error",
            "details": "Unable to connect to data store"
        }), 503


@app.errorhandler(404)
def not_found(e):
    """Handle 404 errors
    
    Catches routes that don't exist (e.g., /products/abc 
    instead of /products/{id}). Provides consistent error 
    format across all 404 scenarios
    """
    return jsonify({
        "error": "NOT_FOUND",
        "message": "The requested resource was not found"
    }), 404


@app.errorhandler(500)
def internal_error(e):
    """Handle 500 errors
    
    Last line of defense: catches unhandled exceptions. In 
    production, this should trigger PagerDuty/incident alerts
    """
    logger.error(f"Internal server error: {e}")
    return jsonify({
        "error": "INTERNAL_SERVER_ERROR",
        "message": "An internal server error occurred"
    }), 500


if __name__ == '__main__':
    # ♡ Allow port configuration for different environments
    port = int(os.environ.get('PORT', 5001))
    # ♡ CRITICAL: debug=True exposes stack traces and enables 
    # code reloading - these are massive security 
    # vulnerabilities in production! Use gunicorn/uwsgi with 
    # proper worker management for production deployments
    app.run(host='0.0.0.0', port=port)