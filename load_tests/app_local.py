from flask import Flask, request, jsonify
from typing import Dict, Any

app = Flask(__name__)

# In-memory storage (hashmap) - key is product_id (integer)
products: Dict[int, Dict[str, Any]] = {}


def validate_product_data(data: Dict[str, Any]) -> tuple[bool, str]:
    """Validate product data according to OpenAPI spec"""
    if not data:
        return False, "No data provided"
    
    # Required fields
    required_fields = ['product_id', 'sku', 'manufacturer', 'category_id', 'weight', 'some_other_id']
    
    for field in required_fields:
        if field not in data:
            return False, f"Missing required field: {field}"
    
    # Validate product_id
    try:
        product_id = int(data['product_id'])
        if product_id < 1:
            return False, "product_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "product_id must be a valid integer"
    
    # Validate sku (string, 1-100 chars)
    if not isinstance(data['sku'], str) or not (1 <= len(data['sku']) <= 100):
        return False, "sku must be a string between 1 and 100 characters"
    
    # Validate manufacturer (string, 1-200 chars)
    if not isinstance(data['manufacturer'], str) or not (1 <= len(data['manufacturer']) <= 200):
        return False, "manufacturer must be a string between 1 and 200 characters"
    
    # Validate category_id
    try:
        category_id = int(data['category_id'])
        if category_id < 1:
            return False, "category_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "category_id must be a valid integer"
    
    # Validate weight
    try:
        weight = int(data['weight'])
        if weight < 0:
            return False, "weight must be a non-negative integer"
    except (ValueError, TypeError):
        return False, "weight must be a valid integer"
    
    # Validate some_other_id
    try:
        some_other_id = int(data['some_other_id'])
        if some_other_id < 1:
            return False, "some_other_id must be a positive integer"
    except (ValueError, TypeError):
        return False, "some_other_id must be a valid integer"
    
    return True, ""


@app.route('/products/<int:productId>', methods=['GET'])
def get_product(productId: int):
    """
    GET /products/{productId}
    Retrieve a product's details using its unique identifier
    """
    # Validate productId is positive
    if productId < 1:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid product ID",
            "details": "Product ID must be a positive integer"
        }), 400
    
    # Check if product exists
    product = products.get(productId)
    
    if not product:
        return jsonify({
            "error": "NOT_FOUND",
            "message": "Product not found",
            "details": f"Product with ID {productId} does not exist"
        }), 404
    
    return jsonify(product), 200


@app.route('/products/<int:productId>/details', methods=['POST'])
def add_product_details(productId: int):
    """
    POST /products/{productId}/details
    Add or update detailed information for a specific product
    """
    # Validate productId is positive
    if productId < 1:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid product ID",
            "details": "Product ID must be a positive integer"
        }), 400
    
    # Get JSON data
    try:
        data = request.get_json()
    except Exception:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Invalid JSON format",
            "details": "Request body must be valid JSON"
        }), 400
    
    # Validate product data
    is_valid, error_message = validate_product_data(data)
    if not is_valid:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "The provided input data is invalid",
            "details": error_message
        }), 400
    
    # Check if product_id in body matches productId in path
    if int(data['product_id']) != productId:
        return jsonify({
            "error": "INVALID_INPUT",
            "message": "Product ID mismatch",
            "details": f"Product ID in URL ({productId}) does not match product_id in body ({data['product_id']})"
        }), 400
    
    # Store product (add or update)
    products[productId] = {
        "product_id": int(data['product_id']),
        "sku": str(data['sku']),
        "manufacturer": str(data['manufacturer']),
        "category_id": int(data['category_id']),
        "weight": int(data['weight']),
        "some_other_id": int(data['some_other_id'])
    }
    
    # Return 204 No Content (success with no body)
    return '', 204


@app.errorhandler(404)
def not_found(e):
    """Handle 404 errors"""
    return jsonify({
        "error": "NOT_FOUND",
        "message": "The requested resource was not found"
    }), 404


@app.errorhandler(500)
def internal_error(e):
    """Handle 500 errors"""
    return jsonify({
        "error": "INTERNAL_SERVER_ERROR",
        "message": "An internal server error occurred"
    }), 500


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5001)