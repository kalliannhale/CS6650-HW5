# diagnostic_locust.py
from locust import HttpUser, task, between
import json
import time

class DiagnosticUser(HttpUser):
    wait_time = between(0.1, 0.5)  # Faster for testing
    
    def on_start(self):
        self.product_id = 123
    
    @task(1)
    def test_health(self):
        """Test health endpoint first"""
        with self.client.get("/health", catch_response=True) as response:
            if response.status_code != 200:
                response.failure(f"Health check failed: {response.status_code}")
    
    @task(2) 
    def test_get_product_with_error_handling(self):
        """Test GET with detailed error handling"""
        with self.client.get(f"/products/{self.product_id}", catch_response=True) as 
response:
            if response.status_code == 429:
                response.failure("Rate limited")
                time.sleep(1)  # Back off when rate limited
            elif response.status_code == 404:
                response.success()  # 404 is expected if product doesn't exist
            elif response.status_code == 503:
                response.failure("Redis connection failed")
            elif response.status_code != 200:
                response.failure(f"Unexpected status: {response.status_code}")
    
    @task(1)
    def test_post_product(self):
        """Test POST with valid data"""
        payload = {
            "product_id": self.product_id,
            "sku": "TEST-SKU-123",
            "manufacturer": "Test Manufacturer", 
            "category_id": 1,
            "weight": 100,
            "some_other_id": 456
        }
        
        with self.client.post(
            f"/products/{self.product_id}/details",
            json=payload,
            catch_response=True
        ) as response:
            if response.status_code == 429:
                response.failure("Rate limited")
                time.sleep(1)
            elif response.status_code == 409:
                response.success()  # Conflict is expected under high concurrency
            elif response.status_code == 503:
                response.failure("Redis connection failed")  
            elif response.status_code not in [204, 409]:
                response.failure(f"Unexpected status: {response.status_code}")
