terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source = "hashicorp/aws"
      # aws_bedrock_guardrail の最新機能をサポートする 6.x 系に限定
      version = "~> 6.0"
    }
  }
}
