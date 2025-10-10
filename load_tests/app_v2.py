from flask import Flask, request, jsonify, g
from typing import Dict, Any, Tuple, Optional
from functools import wraps
from redis.connection import ConnectionPool
from prometheus_flask_exporter import PrometheusMetrics
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_cors import CORS
import os
import json
import redis
import logging
import uuid
import time
import bleach

# ==============================================================================
# LOGGING CONFIGURATION
# ==============================================================================
# Structured logging ensures consistent format across all log messages,
# making it easier to parse and search logs in CloudWatch or ELK stack
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# ==============================================================================
# CONSTANTS & CONFIGURATION
# ==============================================================================
# Centralizing magic numbers makes code maintainable and self-documenting.
# These limits align with the OpenAPI spec and database constraints.

# Product field validation constraints
SKU_MIN_LENGTH = 1
SKU_MAX_LENGTH = 100
MANUFACTURER_MIN_LENGTH = 1
MANUFACTURER_MAX_LENGTH = 200
MIN_POSITIVE_ID = 1
MIN_WEIGHT = 0

# Redis connection parameters
REDIS_MAX_CONNECTIONS = 500  # Pool size for concurrent requests
REDIS_CONNECT_TIMEOUT = 5   # Seconds before connection attempt fails
REDIS_SOCKET_TIMEOUT = 5    # Seconds for read/write operations
REDIS_HEALTH_CHECK_INTERVAL = 30  # Seconds between connection health checks

# Data retention policy
PRODUCT_TTL_SECONDS = 2592000  # 30 days - prevents unbounded memory growth

# Retry configuration for transient failures
MAX_REDIS_RETRIES = 3
RETRY_BACKOFF_BASE = 0.5  # Exponential backoff starting point (seconds)

# Rate limiting thresholds
RATE_LIMIT_PER_MINUTE = 100000
RATE_LIMIT_PER_HOUR = 10000000
RATE_LIMIT_GET_PER_MINUTE = 5000  # More restrictive for read-heavy endpoint

# ==============================================================================
# FLASK APPLICATION SETUP
# ==============================================================================
app = Flask(__name__)

# CORS: Allow cross-origin requests from approved domains
# In production, replace '*' with specific allowed origins from env variable
allowed_origins = os.environ.get('ALLOWED_ORIGINS', '*').split(',')
CORS(app, origins=allowed_origins)

# Prometheus metrics for observability - critical for production monitoring
# Automatically tracks request duration, status codes, and custom metrics
metrics = PrometheusMetrics(app)

# Custom metrics for business-level monitoring
product_get_counter = metrics.counter(
    'product_get_total',
    'Total GET requests for products',
    labels={'status': lambda r: r.status_code}
)

product_post_counter = metrics.counter(
    'product_post_total',
    'Total POST requests for product details',
    labels={'status': lambda r: r.status_code}
)

redis_error_counter = metrics.counter(
    'redis_errors_total',
    'Total Redis connection or operation errors'
)

# ==============================================================================
# REDIS CONNECTION POOL
# ==============================================================================
# Connection pooling prevents TCP handshake overhead on every request
# and enables connection reuse across threads, critical for performance
# at scale (think thousands of requests per second at Netflix/Amazon)

redis_pool = ConnectionPool(
    host=os.environ.get('REDIS_HOST', 'localhost'),
    port=int(os.environ.get('REDIS_PORT', 6379)),
    db=0,
    max_connections=REDIS_MAX_CONNECTIONS,
    socket_connect_timeout=REDIS_CONNECT_TIMEOUT,
    socket_timeout=REDIS_SOCKET_TIMEOUT,
    socket_keepalive=True,  # Prevents idle connection drops
    health_check_interval=REDIS_HEALTH_CHECK_INTERVAL,
    decode_responses=True  # Auto-decode bytes to strings
)


def get_redis_client() -> redis.Redis:
    """
    Factory function to create Redis client from connection pool.
    
    Using a connection pool instead of a single client provides:
    - Automatic connection recovery after transient failures
    - Thread-safe connection management for concurrent requests
    - Reduced latency by reusing established connections
    
    Returns:
        redis.Redis: Thread-safe Redis client instance
    """
    return redis.Redis(connection_pool=redis_pool)


def with_redis_retry(max_retries: int = MAX_REDIS_RETRIES,
                     backoff: float = RETRY_BACKOFF_BASE):
    """
    Decorator implementing exponential backoff retry logic for Redis ops.
    
    Transient network failures are common in distributed systems. This
    decorator automatically retries failed operations with increasing
    delays, following AWS best practices for resilient service design.
    
    Example retry delays: 0.5s, 1.0s, 2.0s (for backoff=0.5, 3 retries)
    
    Args:
        max_retries: Maximum number of retry attempts before giving up
        backoff: Initial delay in seconds (doubles each retry)
        
    Returns:
        Decorated function with automatic retry capability
    """
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            for attempt in range(max_retries):
                try:
                    return f(*args, **kwargs)
                except redis.ConnectionError as e:
                    # Last attempt - re-raise exception to caller
                    if attempt == max_retries - 1:
                        logger.error(
                            f"Redis operation failed after {max_retries} "
                            f"retries: {e}",
                            extra={'request_id': g.get('request_id', 'N/A')}
                        )
                        redis_error_counter.inc()
                        raise
                    
                    # Calculate exponential backoff delay
                    delay = backoff * (2 ** attempt)
                    logger.warning(
                        f"Redis operation failed (attempt {attempt + 1}/"
                        f"{max_retries}), retrying in {delay}s: {e}",
                        extra={'request_id': g.get('request_id', 'N/A')}
                    )
                    time.sleep(delay)
            
            # Final attempt after all retries
            return f(*args, **kwargs)
        return wrapper
    return decorator


# ==============================================================================
# RATE LIMITING
# ==============================================================================
# Protects against abuse, DoS attacks, and ensures fair resource allocation
# across clients. Uses Redis as shared storage for distributed rate limiting
# across multiple application instances behind a load balancer.

limiter = Limiter(
    app=app,
    key_func=get_remote_address,  # Rate limit by client IP
    default_limits=[
        f"{RATE_LIMIT_PER_HOUR} per hour",
        f"{RATE_LIMIT_PER_MINUTE} per minute"
    ],
    storage_uri=(
        f"redis://{os.environ.get('REDIS_HOST', 'localhost')}:"
        f"{os.environ.get('REDIS_PORT', 6379)}"
    ),
    strategy="fixed-window"  # Simple, efficient algorithm for rate limiting
)

# ==============================================================================
# REQUEST/RESPONSE MIDDLEWARE
# ==============================================================================

@app.before_request
def before_request():
    """
    Executed before each request - sets up request-scoped context.
    
    Request ID enables distributed tracing across microservices. When
    service A calls service B, it passes the same request ID, allowing
    you to trace a single user action across multiple services in logs.
    
    This is essential for debugging issues in production at scale.
    """
    # Use client-provided request ID if available (from API Gateway/ALB)
    # Otherwise generate a new UUID for this request
    g.request_id = request.headers.get('X-Request-ID', str(uuid.uuid4()))
    
    # Log request start for audit trail and performance monitoring
    logger.info(
        f"Request started: {request.method} {request.path}",
        extra={
            'request_id': g.request_id,
            'method': request.method,
            'path': request.path,
            'remote_addr': request.remote_addr
        }
    )


@app.after_request
def after_request(response):
    """
    Executed after each request - adds headers and logs response.
    
    Adding request ID to response headers allows clients to reference
    the exact request when reporting issues, making support much easier.
    """
    # Include request ID in response for client-side correlation
    response.headers['X-Request-ID'] = g.request_id
    
    # Log response for monitoring and debugging
    logger.info(
        f"Request completed: {response.status_code}",
        extra={
            'request_id': g.request_id,
            'status_code': response.status_code,
            'content_length': response.content_length
        }
    )
    
    return response

# ==============================================================================
# INPUT VALIDATION & SANITIZATION
# ==============================================================================

def sanitize_string(value: str, max_length: int) -> str:
    """
    Sanitize string input to prevent XSS and injection attacks.
    
    Even though we're storing in Redis (not rendering in browser),
    defense in depth means sanitizing at input. If data is ever
    displayed in a web UI, it's already safe.
    
    Args:
        value: Raw string input from user
        max_length: Maximum allowed length after sanitization
        
    Returns:
        Cleaned string with HTML tags stripped, truncated to max_length
    """
    # bleach.clean removes HTML tags and potentially dangerous content
    cleaned = bleach.clean(value, tags=[], strip=True)
    
    # Enforce length limit to prevent buffer overflow or storage abuse
    return cleaned[:max_length]


def validate_product_data(data: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Comprehensive validation of product data against OpenAPI spec.
    
    Validation at the API boundary prevents invalid data from entering
    the system, maintaining data integrity and preventing downstream
    errors. This is critical for data quality in large-scale systems.
    
    Args:
        data: Dictionary containing product fields from request body
        
    Returns:
        Tuple of (is_valid, error_message). If is_valid is True,
        error_message is empty string. Otherwise, contains detailed
        error description for client debugging.
    """
    # Check for null/empty payload
    if not data:
        return False, "No data provided"
    
    # Define required fields per OpenAPI specification
    required_fields = [
        'product_id',
        'sku',
        'manufacturer',
        'category_id',
        'weight',
        'some_other_id'
    ]
    
    # Verify all required fields are present
    for field in required_fields:
        if field not in data:
            return False, f"Missing required field: {field}"
    
    # -------------------------------------------------------------------------
    # Validate product_id (positive integer)
    # -------------------------------------------------------------------------
    try:
        product_id = int(data['product_id'])
        if product_id < MIN_POSITIVE_ID:
            return False, "product_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "product_id must be a valid integer"
    
    # -------------------------------------------------------------------------
    # Validate sku (string, 1-100 characters)
    # -------------------------------------------------------------------------
    if not isinstance(data['sku'], str):
        return False, "sku must be a string"
    
    sku_length = len(data['sku'])
    if not (SKU_MIN_LENGTH <= sku_length <= SKU_MAX_LENGTH):
        return (
            False,
            f"sku must be between {SKU_MIN_LENGTH} and {SKU_MAX_LENGTH} "
            f"characters"
        )
    
    # -------------------------------------------------------------------------
    # Validate manufacturer (string, 1-200 characters)
    # -------------------------------------------------------------------------
    if not isinstance(data['manufacturer'], str):
        return False, "manufacturer must be a string"
    
    manufacturer_length = len(data['manufacturer'])
    if not (MANUFACTURER_MIN_LENGTH <= manufacturer_length <= 
            MANUFACTURER_MAX_LENGTH):
        return (
            False,
            f"manufacturer must be between {MANUFACTURER_MIN_LENGTH} and "
            f"{MANUFACTURER_MAX_LENGTH} characters"
        )
    
    # -------------------------------------------------------------------------
    # Validate category_id (positive integer)
    # -------------------------------------------------------------------------
    try:
        category_id = int(data['category_id'])
        if category_id < MIN_POSITIVE_ID:
            return False, "category_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "category_id must be a valid integer"
    
    # -------------------------------------------------------------------------
    # Validate weight (non-negative integer)
    # -------------------------------------------------------------------------
    try:
        weight = int(data['weight'])
        if weight < MIN_WEIGHT:
            return False, "weight must be a non-negative integer"
    except (ValueError, TypeError):
        return False, "weight must be a valid integer"
    
    # -------------------------------------------------------------------------
    # Validate some_other_id (positive integer)
    # -------------------------------------------------------------------------
    try:
        some_other_id = int(data['some_other_id'])
        if some_other_id < MIN_POSITIVE_ID:
            return False, "some_other_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "some_other_id must be a valid integer"
    
    # All validations passed
    return True, ""

# ==============================================================================
# API ENDPOINTS
# ==============================================================================

@app.route('/health', methods=['GET'])
def health_check():
    """
    Health check endpoint for AWS Application Load Balancer (ALB).
    
    Returns 200 if both application and Redis are operational.
    Returns 503 if Redis is unavailable.
    Returns 500 if unexpected error occurs.
    """
    try:
        # Create a new Redis client with short timeout for health check
        health_client = redis.Redis(
            connection_pool=redis_pool,
            socket_connect_timeout=2,  # Shorter timeout for health checks
            socket_timeout=2
        )
        
        # Verify Redis connectivity with lightweight PING command
        health_client.ping()
        
        return jsonify({
            "status": "healthy",
            "redis": "connected"
        }), 200
        
    except redis.ConnectionError as e:
        # Redis unavailable - signal ALB to stop routing traffic here
        logger.error(
            f"Health check failed - Redis unreachable: {e}",
            extra={'request_id': g.get('request_id', 'N/A')}
        )
        
        return jsonify({
            "status": "unhealthy",
            "redis": "disconnected"
        }), 503
        
    except Exception as e:
        # Unexpected error - log it but don't crash
        logger.error(
            f"Health check unexpected error: {e}",
            extra={'request_id': g.get('request_id', 'N/A')},
            exc_info=True
        )
        
        return jsonify({
            "status": "unhealthy",
            "error": "internal_error"
        }), 500


@app.route('/products/<int:productId>', methods=['GET'])
#@limiter.limit(f"{RATE_LIMIT_GET_PER_MINUTE} per minute")
@product_get_counter
def get_product(productId: int):
    """
    Retrieve product details by unique identifier.
    
    Path: GET /products/{productId}
    
    This is a read-heavy endpoint in e-commerce (users browse more than
    they buy), so it has stricter rate limiting and could benefit from
    additional caching layers in production.
    
    Args:
        productId: Unique product identifier from URL path
        
    Returns:
        200: Product JSON object
        400: Invalid product ID (must be positive integer)
        404: Product not found
        503: Redis connection failure
        
    Response format (200):
        {
            "product_id": 123,
            "sku": "ABC-123",
            "manufacturer": "ACME Corp",
            "category_id": 5,
            "weight": 100,
            "some_other_id": 789
        }
    """
    logger.info(
        f"GET request for product {productId}",
        extra={'request_id': g.request_id, 'product_id': productId}
    )
    
    # -------------------------------------------------------------------------
    # Validate productId from URL path
    # -------------------------------------------------------------------------
    # Flask already ensures productId is an integer (via <int:productId>)
    # We just need to verify it's positive (business rule validation)
    if productId < MIN_POSITIVE_ID:
        logger.warning(
            f"Invalid product ID: {productId}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid product ID",
            "details": "Product ID must be a positive integer"
        }), 400
    
    try:
        # ---------------------------------------------------------------------
        # Retrieve product from Redis
        # ---------------------------------------------------------------------
        client = get_redis_client()
        
        # Use with_redis_retry decorator logic inline for clarity
        product_json = None
        for attempt in range(MAX_REDIS_RETRIES):
            try:
                product_json = client.get(f"product:{productId}")
                break  # Success - exit retry loop
            except redis.ConnectionError as e:
                if attempt == MAX_REDIS_RETRIES - 1:
                    raise  # Final attempt failed - propagate exception
                
                # Wait before retry with exponential backoff
                delay = RETRY_BACKOFF_BASE * (2 ** attempt)
                logger.warning(
                                        f"Redis GET failed (attempt {attempt + 1}/"
                    f"{MAX_REDIS_RETRIES}), retrying in {delay}s: {e}",
                    extra={'request_id': g.request_id}
                )
                time.sleep(delay)
        
        # ---------------------------------------------------------------------
        # Handle product not found
        # ---------------------------------------------------------------------
        if not product_json:
            logger.info(
                f"Product {productId} not found in Redis",
                extra={'request_id': g.request_id, 'product_id': productId}
            )
            return jsonify({
                "error": "NOT_FOUND",
                "message": "Product not found",
                "details": f"Product with ID {productId} does not exist"
            }), 404
        
        # ---------------------------------------------------------------------
        # Deserialize and return product data
        # ---------------------------------------------------------------------
        product = json.loads(product_json)
        logger.info(
            f"Successfully retrieved product {productId}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        return jsonify(product), 200
        
    except redis.ConnectionError as e:
        # Redis is down - cannot fulfill request
        logger.error(
            f"Redis connection error during GET: {e}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        redis_error_counter.inc()
        
        return jsonify({
            "error": "SERVICE_UNAVAILABLE",
            "message": "Database connection error",
            "details": "Unable to connect to data store"
        }), 503
        
    except json.JSONDecodeError as e:
        # Data corruption in Redis - critical error requiring investigation
        logger.error(
            f"JSON decode error for product {productId}: {e}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        
        return jsonify({
            "error": "INTERNAL_SERVER_ERROR",
            "message": "Data corruption detected",
            "details": "Stored product data is invalid"
        }), 500


@app.route('/products/<int:productId>/details', methods=['POST'])
#@limiter.limit(f"{RATE_LIMIT_PER_MINUTE} per minute")
@product_post_counter
def add_product_details(productId: int):
    """
    Create or update detailed information for a specific product.
    
    Path: POST /products/{productId}/details
    
    This endpoint implements optimistic locking via Redis WATCH to prevent
    lost updates when multiple requests try to modify the same product
    simultaneously. This is critical for data consistency in distributed
    systems where multiple application instances handle concurrent requests.
    
    Args:
        productId: Unique product identifier from URL path
        
    Request Body:
        {
            "product_id": 123,       # Must match URL productId
            "sku": "ABC-123",
            "manufacturer": "ACME Corp",
            "category_id": 5,
            "weight": 100,
            "some_other_id": 789
        }
        
    Returns:
        204: Product successfully created/updated (no content)
        400: Invalid input (validation failure or ID mismatch)
        409: Concurrent modification conflict (retry recommended)
        503: Redis connection failure
    """
    logger.info(
        f"POST request for product {productId}",
        extra={'request_id': g.request_id, 'product_id': productId}
    )
    
    # -------------------------------------------------------------------------
    # Validate productId from URL path
    # -------------------------------------------------------------------------
    if productId < MIN_POSITIVE_ID:
        logger.warning(
            f"Invalid product ID in URL: {productId}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid product ID",
            "details": "Product ID must be a positive integer"
        }), 400
    
    # -------------------------------------------------------------------------
    # Parse and validate request body
    # -------------------------------------------------------------------------
    try:
        data = request.get_json()
    except Exception as e:
        logger.warning(
            f"Invalid JSON in request body: {e}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid JSON format",
            "details": "Request body must be valid JSON"
        }), 400
    
    # Validate product data against business rules
    is_valid, error_message = validate_product_data(data)
    if not is_valid:
        logger.warning(
            f"Validation failed for product {productId}: {error_message}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "The provided input data is invalid",
            "details": error_message
        }), 400
    
    # -------------------------------------------------------------------------
    # Verify product_id consistency between URL and body
    # -------------------------------------------------------------------------
    # This prevents accidental updates to wrong products and catches
    # client-side bugs early
    if int(data['product_id']) != productId:
        logger.warning(
            f"Product ID mismatch: URL={productId}, "
            f"body={data['product_id']}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Product ID mismatch",
            "details": (
                f"Product ID in URL ({productId}) does not match "
                f"product_id in body ({data['product_id']})"
            )
        }), 400
    
    try:
        # ---------------------------------------------------------------------
        # Sanitize string inputs to prevent XSS and injection
        # ---------------------------------------------------------------------
        # Defense in depth: sanitize even though we're not rendering HTML
        sanitized_sku = sanitize_string(data['sku'], SKU_MAX_LENGTH)
        sanitized_manufacturer = sanitize_string(
            data['manufacturer'],
            MANUFACTURER_MAX_LENGTH
        )
        
        # ---------------------------------------------------------------------
        # Prepare normalized product object for storage
        # ---------------------------------------------------------------------
        # Explicit type casting ensures data consistency in Redis
        product = {
            "product_id": int(data['product_id']),
            "sku": sanitized_sku,
            "manufacturer": sanitized_manufacturer,
            "category_id": int(data['category_id']),
            "weight": int(data['weight']),
            "some_other_id": int(data['some_other_id'])
        }
        
        # ---------------------------------------------------------------------
        # Save to Redis with optimistic locking
        # ---------------------------------------------------------------------
        # WATCH monitors the key for changes by other clients. If the key
        # is modified between WATCH and EXEC, the transaction aborts with
        # WatchError, allowing us to retry or return 409 Conflict.
        
        client = get_redis_client()
        redis_key = f"product:{productId}"
        
        # Retry loop for handling concurrent modification conflicts
        for attempt in range(MAX_REDIS_RETRIES):
            try:
                # Create pipeline for atomic transaction
                pipe = client.pipeline()
                
                # Start watching key for concurrent modifications
                pipe.watch(redis_key)
                
                # Begin transaction block
                pipe.multi()
                
                # Set product data with TTL to prevent unbounded memory
                # SETEX is atomic - sets value and expiration in one operation
                pipe.setex(
                    redis_key,
                    PRODUCT_TTL_SECONDS,
                    json.dumps(product)
                )
                
                # Execute transaction - raises WatchError if key was modified
                pipe.execute()
                
                # Success - log and return
                logger.info(
                    f"Successfully saved product {productId}",
                    extra={
                        'request_id': g.request_id,
                        'product_id': productId,
                        'attempt': attempt + 1
                    }
                )
                
                # Return 204 No Content per REST best practices
                # (successful write operation with no response body needed)
                return '', 204
                
            except redis.WatchError:
                # Another client modified the product during our transaction
                # This is expected behavior under high concurrency
                
                if attempt == MAX_REDIS_RETRIES - 1:
                    # Exhausted all retries - return 409 Conflict
                    logger.warning(
                        f"Concurrent modification conflict for product "
                        f"{productId} after {MAX_REDIS_RETRIES} attempts",
                        extra={
                            'request_id': g.request_id,
                            'product_id': productId
                        }
                    )
                    
                    return jsonify({
                        "error": "CONFLICT",
                        "message": "Concurrent modification detected",
                        "details": (
                            "Another request modified this product "
                            "simultaneously. Please retry your request."
                        )
                    }), 409
                
                # Wait briefly before retry (brief delay reduces contention)
                delay = RETRY_BACKOFF_BASE * (2 ** attempt)
                logger.info(
                    f"Retrying product {productId} save after conflict "
                    f"(attempt {attempt + 1}/{MAX_REDIS_RETRIES})",
                    extra={'request_id': g.request_id}
                )
                time.sleep(delay)
                continue
                
            finally:
                # Always unwatch and close pipeline to prevent resource leak
                # reset() cleans up pipeline state regardless of success/failure
                pipe.reset()
        
    except redis.ConnectionError as e:
        # Redis is down - cannot fulfill request
        logger.error(
            f"Redis connection error during POST: {e}",
            extra={'request_id': g.request_id, 'product_id': productId}
        )
        redis_error_counter.inc()
        
        return jsonify({
            "error": "SERVICE_UNAVAILABLE",
            "message": "Database connection error",
            "details": "Unable to connect to data store"
        }), 503

# ==============================================================================
# ERROR HANDLERS
# ==============================================================================
# Centralized error handling ensures consistent error response format
# across all failure scenarios, improving client integration experience

@app.errorhandler(404)
def not_found(e):
    """
    Handle 404 Not Found errors.
    
    Triggered when a route doesn't exist or Flask can't match the URL.
    Returns consistent error format for client-side error handling.
    """
    logger.warning(
        f"404 Not Found: {request.path}",
        extra={
            'request_id': g.get('request_id', 'N/A'),
            'path': request.path
        }
    )
    
    return jsonify({
        "error": "NOT_FOUND",
        "message": "The requested resource was not found",
        "details": f"No endpoint exists at {request.path}"
    }), 404


@app.errorhandler(500)
def internal_error(e):
    """
    Handle 500 Internal Server Error.
    
    Catches unhandled exceptions that slip through endpoint logic.
    Logs full stack trace for debugging while returning safe error
    message to client (never expose internal details to users).
    """
    logger.error(
        f"Internal server error: {e}",
        extra={'request_id': g.get('request_id', 'N/A')},
        exc_info=True  # Includes full stack trace in logs
    )
    
    return jsonify({
        "error": "INTERNAL_SERVER_ERROR",
        "message": "An internal server error occurred",
        "details": "Please contact support with your request ID"
    }), 500


@app.errorhandler(429)
def rate_limit_exceeded(e):
    """
    Handle 429 Too Many Requests (rate limit exceeded).
    
    Automatically triggered by Flask-Limiter when client exceeds
    configured rate limits. Informs client to back off.
    """
    logger.warning(
        f"Rate limit exceeded: {request.remote_addr}",
        extra={
            'request_id': g.get('request_id', 'N/A'),
            'remote_addr': request.remote_addr
        }
    )
    
    return jsonify({
        "error": "RATE_LIMIT_EXCEEDED",
        "message": "Too many requests",
        "details": (
            "You have exceeded the rate limit. "
            "Please wait before making additional requests."
        )
    }), 429

# ==============================================================================
# APPLICATION ENTRY POINT
# ==============================================================================

if __name__ == '__main__':
    # Get port from environment (AWS ECS/Fargate injects PORT variable)
    port = int(os.environ.get('PORT', 5001))
    
    # CRITICAL: Never use debug=True in production
    # - Exposes internal code and stack traces to users
    # - Enables arbitrary code execution via debug console
    # - Disables some security features
    # - Impacts performance
    
    # For production, use proper WSGI server like Gunicorn:
    # gunicorn --workers 4 --bind 0.0.0.0:5001 app:app
    
    logger.info(
        f"Starting Flask application on port {port}",
        extra={
            'port': port,
            'redis_host': os.environ.get('REDIS_HOST', 'localhost'),
            'redis_port': os.environ.get('REDIS_PORT', 6379)
        }
    )
    
    # Bind to 0.0.0.0 to accept connections from any network interface
    # Required for Docker containers and AWS ECS/Fargate
    app.run(host='0.0.0.0', port=port, debug=False)