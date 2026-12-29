variable "aws_region" {
  description = "AWS region."
  type        = string
  default     = "us-east-1"
}

variable "name" {
  description = "Name prefix for every resource (also the Dynatrace cluster name / host group)."
  type        = string
  default     = "lakeside-mutual-demo"
}

variable "instance_type" {
  description = "EC2 instance type. m6i.xlarge = 4 vCPU / 16 GiB. The images are linux/amd64 by default, so stay on x86 unless you build arm64 images."
  type        = string
  default     = "m6i.xlarge"
}

variable "root_volume_size" {
  description = "Root volume size in GB (gp3)."
  type        = number
  default     = 60
}

variable "allow_dynatrace_vpn" {
  description = "Allow the VPN gateway hostnames in dynatrace_vpn_gateways to reach the ports in vpn_ports (default: SSH 22 and port 80)."
  type        = bool
  default     = true
}

variable "dynatrace_vpn_gateways" {
  description = "Full-tunnel corporate VPN gateway hostnames; each A record is allowed as /32. Internal data: set it in a git-ignored *.auto.tfvars file, never in tracked files."
  type        = list(string)
  default     = []
}

variable "vpn_ports" {
  description = "Port groups the VPN gateways may reach: ssh (22), portal (80, which also serves the consoles and Locust by host name), consoles (8081-8083), locust (8089). The corporate firewall resets 8081-8089, so the default is ssh + portal."
  type        = list(string)
  default     = ["ssh", "portal"]

  validation {
    condition     = alltrue([for p in var.vpn_ports : contains(["ssh", "portal", "consoles", "locust"], p)])
    error_message = "vpn_ports entries must be ssh, portal, consoles or locust."
  }
}

variable "allowed_cidrs" {
  description = "Extra IPv4 CIDRs allowed to reach SSH, the gateway and Locust, e.g. [\"203.0.113.10/32\"] for an office range or another VPN egress range. Keep real values in git-ignored tfvars."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for c in var.allowed_cidrs : can(cidrhost(c, 0))])
    error_message = "Every allowed_cidrs entry must be a valid IPv4 CIDR such as 203.0.113.10/32."
  }
}

variable "allowed_cidr" {
  description = "Deprecated: use allowed_cidrs. A single extra CIDR, kept so older terraform.tfvars files still work."
  type        = string
  default     = null

  validation {
    condition     = var.allowed_cidr == null || can(cidrhost(coalesce(var.allowed_cidr, "0.0.0.0/32"), 0))
    error_message = "allowed_cidr must be a valid IPv4 CIDR such as 203.0.113.10/32."
  }
}

variable "key_name" {
  description = "Existing EC2 key pair name for SSH. Ignored when ssh_public_key_path is set. Leave both unset to use SSM Session Manager only."
  type        = string
  default     = null
}

variable "ssh_public_key_path" {
  description = "Path to a local SSH public key (e.g. ~/.ssh/lakeside-demo.pub) to import as a new EC2 key pair for SSH as ubuntu@<ip>."
  type        = string
  default     = ""
}

variable "create_vpc" {
  description = "false = use the default VPC; true = create a minimal VPC with one public subnet."
  type        = bool
  default     = false
}

variable "vpc_cidr" {
  description = "CIDR of the VPC when create_vpc = true."
  type        = string
  default     = "10.42.0.0/16"
}

variable "create_eip" {
  description = "Attach an Elastic IP so the URLs survive instance stop/start."
  type        = bool
  default     = true
}

variable "repo_url" {
  description = "Git repository that holds the Helm chart and bootstrap script."
  type        = string
  default     = "https://github.com/MarteagaJ/dt-insurance-demo"
}

variable "repo_branch" {
  description = "Branch (or tag) to check out."
  type        = string
  default     = "main"
}

variable "image_tag" {
  description = "Image tag for every service (latest tracks main)."
  type        = string
  default     = "latest"
}

variable "k3s_version" {
  description = "k3s version, e.g. v1.34.3+k3s1. Empty = current stable channel."
  type        = string
  default     = ""
}

variable "dynakube_mode" {
  description = "cloudnative | appmonitoring | none (none = OTel-only, no Dynatrace Operator)."
  type        = string
  default     = "cloudnative"

  validation {
    condition     = contains(["cloudnative", "appmonitoring", "none"], var.dynakube_mode)
    error_message = "dynakube_mode must be cloudnative, appmonitoring or none."
  }
}

variable "dt_env_url" {
  description = "Dynatrace environment URL, e.g. https://abc12345.live.dynatrace.com (no trailing slash)."
  type        = string
}

variable "dt_operator_token" {
  description = "Dynatrace Operator token (see deploy/dynatrace/README.md). Required unless dynakube_mode = none."
  type        = string
  default     = ""
  sensitive   = true
}

variable "dt_ingest_token" {
  description = "Dynatrace data ingest token (metrics.ingest, logs.ingest, openTelemetryTrace.ingest)."
  type        = string
  default     = ""
  sensitive   = true
}

variable "dt_api_token" {
  description = "App token. Platform token (dt0s16..., recommended): openpipeline:traces:ingest, openpipeline:metrics:ingest, openpipeline:logs:ingest, openpipeline:events.davis:ingest, openpipeline:bizevents:ingest. Or classic (dt0c01...): openTelemetryTrace.ingest, metrics.ingest, logs.ingest, events.ingest, bizevents.ingest."
  type        = string
  default     = ""
  sensitive   = true
}

variable "helm_extra_args" {
  description = "Extra arguments for helm upgrade --install, e.g. \"--set browserTraffic.concurrency=1\"."
  type        = string
  default     = ""
}

# ----------------------------------------------------------------------------- Dynatrace tagging policy
variable "owner_email" {
  description = "Mandatory tag dt_owner_email: an active Dynatrace employee address ending in @dynatrace.com. Cleanup jobs stop or terminate resources whose owner is invalid."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@dynatrace\\.com$", var.owner_email))
    error_message = "owner_email must be a Dynatrace address ending in @dynatrace.com."
  }
}

variable "owner_team" {
  description = "Optional tag dt_owner_team: Entra ID R&D Dynamic Security Group name (e.g. rd-sg-team-finops-cloud-engineering), used if dt_owner_email is invalid."
  type        = string
  default     = ""

  validation {
    condition     = var.owner_team == "" || can(regex("^rd-sg-", var.owner_team))
    error_message = "owner_team must follow the R&D Dynamic Security Group naming convention (rd-sg-...)."
  }
}

variable "owner_capability" {
  description = "Optional tag dt_owner_capability: capability name."
  type        = string
  default     = ""
}

variable "purpose" {
  description = "Optional tag dt_purpose (mandatory only for AI services such as Bedrock or SageMaker, which this stack does not use)."
  type        = string
  default     = ""
}

variable "should_be_reserved" {
  description = "Tag ShouldBeReserved: set true if the instance will run for more than 3 months so FinOps can reserve capacity."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Extra tags for every resource."
  type        = map(string)
  default     = {}
}
