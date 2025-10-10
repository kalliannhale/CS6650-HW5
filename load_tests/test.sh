#!/bin/bash

echo "🧪 Testing Containerized API..."

# Test 1: Health Check
echo -e "\n1️⃣ Health Check:"
curl -s http://localhost:5001/health
echo ""

# Test 2: Create Product
echo -e "\n2️⃣ Creating Product 12345:"
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://localhost:5001/products/12345/details \
  -H "Content-Type: application/json" \
  -d '{
    "product_id": 12345,
    "sku": "ABC-123-XYZ",
    "manufacturer": "Acme Corporation",
    "category_id": 456,
    "weight": 1250,
    "some_other_id": 789
  }')
echo "HTTP Status: $HTTP_CODE"
if [ "$HTTP_CODE" = "204" ]; then
    echo "✅ Created successfully (204 No Content)"
else
    echo "❌ Failed with status $HTTP_CODE"
fi

# Test 3: Retrieve Product
echo -e "\n3️⃣ Retrieving Product 12345:"
curl -s http://localhost:5001/products/12345
echo ""

# Test 4: Non-existent Product
echo -e "\n4️⃣ Testing 404 (Product 99999):"
curl -s http://localhost:5001/products/99999
echo ""

# Test 5: Invalid Product (negative ID)
echo -e "\n5️⃣ Testing 400 (Invalid Product -1):"
curl -s http://localhost:5001/products/-1
echo ""

echo -e "\n✅ All tests complete!"