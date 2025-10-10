# terraform/main.tf

terraform {
  required_version = ">= 1.0"
  
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    docker = {
      source  = "kreuzwerker/docker"
      version = "~> 3.0"
    }
  }
}

# ============================================================================
# PROVIDERS
# ============================================================================

provider "aws" {
  region = var.aws_region  # us-east-1
}

# Get ECR authorization token AFTER ECR module creates the repository
data "aws_ecr_authorization_token" "registry" {
  depends_on = [module.ecr]
}

# Configure Docker provider with ECR authentication
provider "docker" {
  registry_auth {
    address  = "${data.aws_ecr_authorization_token.registry.proxy_endpoint}"
    username = data.aws_ecr_authorization_token.registry.user_name
    password = data.aws_ecr_authorization_token.registry.password
  }
}

# ============================================================================
# IAM ROLE (Reuse existing LabRole)
# ============================================================================

data "aws_iam_role" "lab_role" {
  name = "LabRole"
}

# ============================================================================
# MODULES
# ============================================================================

# Network: VPC, Subnets, Security Groups, ALB
module "network" {
  source         = "./modules/network"
  service_name   = var.service_name
  container_port = var.container_port
}

# ECR: Container Registry
module "ecr" {
  source          = "./modules/ecr"
  repository_name = var.ecr_repository_name
}

# CloudWatch Logs
module "logging" {
  source            = "./modules/logging"
  service_name      = var.service_name
  retention_in_days = var.log_retention_days
}

# ElastiCache: Redis Cluster
module "elasticache" {
  source             = "./modules/elasticache"
  service_name       = var.service_name
  subnet_ids         = module.network.subnet_ids
  security_group_ids = [module.network.security_group_id]
}

# ECS: Fargate Tasks and Service
module "ecs" {
  source             = "./modules/ecs"
  service_name       = var.service_name
  image              = "${module.ecr.repository_url}:latest"
  container_port     = var.container_port
  subnet_ids         = module.network.subnet_ids
  security_group_ids = [module.network.security_group_id]
  execution_role_arn = data.aws_iam_role.lab_role.arn
  task_role_arn      = data.aws_iam_role.lab_role.arn
  log_group_name     = module.logging.log_group_name
  ecs_count          = var.ecs_count
  region             = var.aws_region
  redis_host         = module.elasticache.redis_endpoint
  redis_port         = module.elasticache.redis_port
  target_group_arn   = module.network.target_group_arn
  alb_listener_arn   = module.network.alb_listener_arn
  
  depends_on = [docker_registry_image.app]
}

# ============================================================================
# DOCKER: Build and Push Image to ECR
# ============================================================================

# Build Docker image locally
resource "docker_image" "app" {
  name = "${module.ecr.repository_url}:latest"
  
  build {
    context    = "${path.module}/../src"
    dockerfile = "Dockerfile"
    platform   = "linux/amd64"  # Required for AWS Fargate (even on M1/M2 Macs)
    no_cache   = false
  }
  
  # Rebuild when source code changes
  triggers = {
    dir_sha1 = sha1(join("", [
      for f in fileset("${path.module}/../src", "**") : 
      filesha1("${path.module}/../src/${f}")
    ]))
  }
  
  depends_on = [module.ecr]
}

# Push image to ECR
resource "docker_registry_image" "app" {
  name          = docker_image.app.name
  keep_remotely = true  # Don't delete from ECR when destroying Terraform
  
  depends_on = [
    docker_image.app,
    module.ecr
  ]
}