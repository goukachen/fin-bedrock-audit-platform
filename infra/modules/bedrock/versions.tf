terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source = "hashicorp/aws"
      # aws_bedrock_guardrail / aws_bedrock_guardrail_version をサポートする 5.x 系に限定
      version = ">= 5.80.0, < 6.0.0"
    }
  }
}
