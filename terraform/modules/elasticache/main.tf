# modules/elasticache/main.tf

resource "aws_elasticache_subnet_group" "this" {
  name       = "${var.service_name}-redis-subnet-group"
  subnet_ids = var.subnet_ids

  tags = {
    Name = "${var.service_name}-redis-subnet-group"
  }
}

resource "aws_elasticache_cluster" "this" {
  cluster_id           = "${var.service_name}-redis"
  engine               = "redis"
  node_type            = "cache.t3.micro"  # Free tier eligible
  num_cache_nodes      = 1
  parameter_group_name = "default.redis7"
  engine_version       = "7.0"
  port                 = 6379
  
  subnet_group_name    = aws_elasticache_subnet_group.this.name
  security_group_ids   = var.security_group_ids
  
  # Important: Allow Terraform to delete this
  apply_immediately    = true
  
  tags = {
    Name = "${var.service_name}-redis"
  }
  
  # Ensure subnet group is created first
  depends_on = [aws_elasticache_subnet_group.this]
}