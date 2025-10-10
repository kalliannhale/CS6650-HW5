"""
Locust load testing script for CS6650 E-commerce API (Updated)

This script is tailored to the provided app.py and simulates:
- 70% reads (GET products)
- 20% writes (POST product details)
- 10% health checks

Run with: locust -f locustfile.py --host=http://YOUR_ALB_DNS
"""

from locust import FastHttpUser, task, between, events, run_single_user
import random
import json
import logging
import os

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class EcommerceUser(FastHttpUser):
    """
    Simulates an e-commerce API user.
    Wait time between requests: 1-3 seconds.
    """
    wait_time = between(1, 3)
    
    def on_start(self):
        """Called when a simulated user starts."""
        self.product_ids = list(range(1, 1001))
        logger.info(f"User started: {id(self)}")
    
    @task(70)
    def browse_products(self):
        """GET /products/{id} - The most common operation."""
        product_id = random.choice(self.product_ids)
        
        with self.client.get(
            f"/products/{product_id}",
            catch_response=True,
            name="/products/[id] (GET)"
        ) as response:
            if response.status_code == 200:
                try:
                    data = response.json()
                    if data.get("product_id") == product_id:
                        response.success()
                    else:
                        response.failure(f"Validation Error: product_id mismatch. Got {data.get('product_id')}")
                except json.JSONDecodeError:
                    response.failure("Invalid JSON response")
            elif response.status_code == 404:
                # 404 is an expected and valid response when a product doesn't exist.
                response.success()
            else:
                # Any other code (like 503 if Redis is down) is a failure.
                response.failure(f"Unexpected GET status: {response.status_code}")
    
    @task(20)
    def create_or_update_product(self):
        """POST /products/{id}/details - Write operations."""
        product_id = random.randint(1, 1000)
        
        # This payload perfectly matches the validation in app.py
        product_data = {
            "product_id": product_id,
            "sku": f"SKU-LOAD-{product_id}-{random.randint(1000, 9999)}",
            "manufacturer": random.choice([
                "LoadTest Corp", "Stress Industries", "Benchmark Ltd"
            ]),
            "category_id": random.randint(1, 20),
            "weight": random.randint(1, 5000),
            "some_other_id": random.randint(1, 1000)
        }
        
        with self.client.post(
            f"/products/{product_id}/details",
            json=product_data,
            catch_response=True,
            name="/products/[id]/details (POST)"
        ) as response:
            if response.status_code == 204:
                # Success - product created/updated
                response.success()
            elif response.status_code == 400:
                # Expected for validation errors (e.g., mismatched ID in body vs URL, though our script prevents this)
                response.success()
            # NOTE: Removed the 409 Conflict check, as the new app.py does not implement it.
            else:
                # Any other code (like 503 if Redis is down) is a failure.
                response.failure(f"Unexpected POST status: {response.status_code}")

    @task(10)
    def health_check(self):
        """GET /health - Simulate monitoring systems."""
        with self.client.get(
            "/health",
            catch_response=True,
            name="/health (GET)"
        ) as response:
            if response.status_code == 200:
                try:
                    data = response.json()
                    # The app.py returns {"status": "healthy", "redis": "connected"}
                    if data.get("status") == "healthy":
                        response.success()
                    else:
                        response.failure(f"Unhealthy status reported: {data}")
                except json.JSONDecodeError:
                    response.failure("Invalid JSON in health check")
            # The app.py correctly returns 503 if Redis is down. We mark this as a failure.
            elif response.status_code == 503:
                response.failure("Health check failed - service reports unhealthy")
            else:
                response.failure(f"Unexpected health check status: {response.status_code}")
    
    def on_stop(self):
        """
        Called when a simulated user stops.
        Log final statistics for this user.
        """
        logger.info(
            f"User stopped: {id(self)} | "
            f"Requests: {self.requests_made} | "
            f"Errors: {self.errors}"
        )


# Custom event handlers for detailed reporting

@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    """Called when the load test starts"""
    logger.info("=" * 60)
    logger.info("🦗 LOCUST LOAD TEST STARTING")
    logger.info(f"Target host: {environment.host}")
    logger.info("=" * 60)


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs):
    """Called when the load test stops"""
    logger.info("=" * 60)
    logger.info("🦗 LOCUST LOAD TEST COMPLETED")
    logger.info(f"Total requests: {environment.stats.total.num_requests}")
    logger.info(f"Total failures: {environment.stats.total.num_failures}")
    logger.info(
        f"Average response time: {environment.stats.total.avg_response_time:.2f}ms"
    )
    logger.info(
        f"Requests per second: {environment.stats.total.total_rps:.2f}"
    )
    logger.info("=" * 60)


# Configuration for running from command line
if __name__ == "__main__":
    
    # For quick local testing
    EcommerceUser.host = os.getenv(
        "TARGET_HOST",
        "http://localhost:5001"
    )
    run_single_user(EcommerceUser)
