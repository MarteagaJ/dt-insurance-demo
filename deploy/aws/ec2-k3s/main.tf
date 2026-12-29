# Option B: one EC2 instance running k3s with the whole demo, the Dynatrace Operator and continuous load.
# Tokens go to SSM Parameter Store (SecureString); the instance reads them with its IAM role, so they are
# not in user data. They are still in the Terraform state: keep the state private.

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40, < 7.0"
    }
    dns = {
      source  = "hashicorp/dns"
      version = ">= 3.4, < 4.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
  default_tags {
    tags = local.common_tags
  }
  # Tags added by account automation (e.g. ACE:CREATED-BY): leave them in place.
  ignore_tags {
    key_prefixes = ["ACE:"]
  }
}

locals {
  # Dynatrace cloud tagging policy: dt_owner_email is mandatory on EC2, EBS, S3, RDS, EKS/ECS and AI
  # services; dt_owner_team is the fallback owner; dt_purpose is required only for AI services.
  policy_tags = merge(
    {
      dt_owner_email   = var.owner_email
      ShouldBeReserved = var.should_be_reserved ? "TRUE" : "FALSE"
    },
    var.owner_team != "" ? { dt_owner_team = var.owner_team } : {},
    var.owner_capability != "" ? { dt_owner_capability = var.owner_capability } : {},
    var.purpose != "" ? { dt_purpose = var.purpose } : {},
  )
  common_tags = merge({
    project    = "dt-insurance-demo"
    app        = "lakeside-mutual"
    managed-by = "terraform"
  }, local.policy_tags, var.tags)

  ssm_prefix = "/${var.name}"
  # Graviton families (m7g, t4g, c7g, ...) need arm64 AMIs and arm64 images.
  arch = can(regex("^[a-z]+[0-9]+[a-z]*g[a-z]*\\.", var.instance_type)) ? "arm64" : "amd64"
}

# ----------------------------------------------------------------------------- network
data "aws_vpc" "default" {
  count   = var.create_vpc ? 0 : 1
  default = true
}

data "aws_subnets" "default" {
  count = var.create_vpc ? 0 : 1
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default[0].id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_vpc" "this" {
  count                = var.create_vpc ? 1 : 0
  cidr_block           = var.vpc_cidr
  enable_dns_hostnames = true
  enable_dns_support   = true
  tags                 = { Name = var.name }
}

resource "aws_internet_gateway" "this" {
  count  = var.create_vpc ? 1 : 0
  vpc_id = aws_vpc.this[0].id
  tags   = { Name = var.name }
}

resource "aws_subnet" "public" {
  count                   = var.create_vpc ? 1 : 0
  vpc_id                  = aws_vpc.this[0].id
  cidr_block              = cidrsubnet(var.vpc_cidr, 8, 1)
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = true
  tags                    = { Name = "${var.name}-public" }
}

resource "aws_route_table" "public" {
  count  = var.create_vpc ? 1 : 0
  vpc_id = aws_vpc.this[0].id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this[0].id
  }
  tags = { Name = "${var.name}-public" }
}

resource "aws_route_table_association" "public" {
  count          = var.create_vpc ? 1 : 0
  subnet_id      = aws_subnet.public[0].id
  route_table_id = aws_route_table.public[0].id
}

locals {
  vpc_id    = var.create_vpc ? aws_vpc.this[0].id : data.aws_vpc.default[0].id
  subnet_id = var.create_vpc ? aws_subnet.public[0].id : sort(data.aws_subnets.default[0].ids)[0]
}

# Inbound sources: the public IPs of the corporate full-tunnel VPN gateways (resolved from DNS at plan
# time, so a gateway that moves is picked up by the next apply) plus any extra CIDRs.
data "dns_a_record_set" "vpn_gateway" {
  for_each = var.allow_dynatrace_vpn ? toset(var.dynatrace_vpn_gateways) : toset([])
  host     = each.value
}

locals {
  vpn_cidrs = {
    for host, rec in data.dns_a_record_set.vpn_gateway :
    host => [for ip in rec.addrs : "${ip}/32"]
  }

  ingress_ports = {
    ssh      = { from = 22, to = 22, what = "SSH" }
    portal   = { from = 80, to = 80, what = "gateway port 80 (portal + host-routed consoles/Locust)" }
    consoles = { from = 8081, to = 8083, what = "agent/underwriter consoles, control panel" }
    locust   = { from = 8089, to = 8089, what = "Locust UI" }
  }

  # source CIDR => { label for the rule description, port groups it may reach }. VPN gateways get only
  # vpn_ports (the corporate firewall resets 8081-8089 anyway, and 4 rules per gateway would exceed the
  # security group's 60-rule quota); allowed_cidrs get every port and win over a VPN entry for the same CIDR.
  ingress_sources = merge(
    merge([for host, cidrs in local.vpn_cidrs : {
      for cidr in cidrs : cidr => { label = "Dynatrace VPN ${split(".", host)[0]}", ports = var.vpn_ports }
    }]...),
    { for cidr in concat(var.allowed_cidrs, var.allowed_cidr == null ? [] : [var.allowed_cidr]) :
    cidr => { label = "allowed_cidrs", ports = keys(local.ingress_ports) } },
  )

  ingress_rules = merge([
    for cidr, src in local.ingress_sources : {
      for port_key in src.ports :
      "${port_key}|${cidr}" => {
        cidr        = cidr
        from        = local.ingress_ports[port_key].from
        to          = local.ingress_ports[port_key].to
        description = "${local.ingress_ports[port_key].what} from ${src.label}"
      }
    }
  ]...)
}

resource "aws_security_group" "this" {
  name        = "${var.name}-sg"
  description = "Lakeside Mutual demo: SSH, gateway and Locust from allowed_cidr only"
  vpc_id      = local.vpc_id
  tags        = { Name = "${var.name}-sg" }

  lifecycle {
    # The description is immutable (changing it replaces the group); the rules below hold the real policy.
    ignore_changes = [description]
  }
}

resource "aws_vpc_security_group_ingress_rule" "this" {
  for_each = local.ingress_rules

  security_group_id = aws_security_group.this.id
  description       = each.value.description
  cidr_ipv4         = each.value.cidr
  ip_protocol       = "tcp"
  from_port         = each.value.from
  to_port           = each.value.to

  lifecycle {
    precondition {
      condition     = length(local.ingress_sources) > 0
      error_message = "No inbound sources: set allow_dynatrace_vpn = true and/or allowed_cidrs."
    }
    precondition {
      condition     = length(local.ingress_rules) <= 60
      error_message = "More than 60 inbound rules (the default security group quota): trim vpn_ports, dynatrace_vpn_gateways or allowed_cidrs."
    }
  }
}

resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.this.id
  description       = "All outbound (images, Dynatrace, package mirrors)"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}

# ----------------------------------------------------------------------------- secrets (SSM)
# "none" marks an unset token (SSM does not allow empty values).
resource "aws_ssm_parameter" "dt_operator_token" {
  name  = "${local.ssm_prefix}/dt_operator_token"
  type  = "SecureString"
  value = var.dt_operator_token != "" ? var.dt_operator_token : "none"
}

resource "aws_ssm_parameter" "dt_ingest_token" {
  name  = "${local.ssm_prefix}/dt_ingest_token"
  type  = "SecureString"
  value = var.dt_ingest_token != "" ? var.dt_ingest_token : "none"
}

resource "aws_ssm_parameter" "dt_api_token" {
  name  = "${local.ssm_prefix}/dt_api_token"
  type  = "SecureString"
  value = var.dt_api_token != "" ? var.dt_api_token : "none"
}

# ----------------------------------------------------------------------------- IAM (SSM access)
data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  name               = "${var.name}-instance"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

# Session Manager (shell without SSH) and the SSM agent.
resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.this.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_caller_identity" "current" {}

data "aws_iam_policy_document" "read_tokens" {
  statement {
    actions   = ["ssm:GetParameter", "ssm:GetParameters"]
    resources = ["arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter${local.ssm_prefix}/*"]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${var.aws_region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "read_tokens" {
  name   = "read-dynatrace-tokens"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.read_tokens.json
}

resource "aws_iam_instance_profile" "this" {
  name = "${var.name}-instance"
  role = aws_iam_role.this.name
}

# ----------------------------------------------------------------------------- SSH key
# Either import a local public key (ssh_public_key_path) or reuse an existing key pair (key_name).
# SSM Session Manager works either way.
resource "aws_key_pair" "this" {
  count      = var.ssh_public_key_path != "" ? 1 : 0
  key_name   = "${var.name}-key"
  public_key = trimspace(file(pathexpand(var.ssh_public_key_path)))
}

locals {
  key_name = var.ssh_public_key_path != "" ? aws_key_pair.this[0].key_name : var.key_name
}

# ----------------------------------------------------------------------------- instance
data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-${local.arch}-server-*"]
  }
  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

resource "aws_instance" "this" {
  ami                         = data.aws_ami.ubuntu.id
  instance_type               = var.instance_type
  subnet_id                   = local.subnet_id
  vpc_security_group_ids      = [aws_security_group.this.id]
  key_name                    = local.key_name
  iam_instance_profile        = aws_iam_instance_profile.this.name
  associate_public_ip_address = true

  root_block_device {
    volume_size           = var.root_volume_size
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true
    # Provider default_tags do not reach the root volume, and EBS is in the mandatory tagging scope.
    tags = merge(local.common_tags, { Name = "${var.name}-root" })
  }

  metadata_options {
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 2
  }

  user_data = templatefile("${path.module}/cloud-init.sh.tftpl", {
    aws_region      = var.aws_region
    ssm_prefix      = local.ssm_prefix
    cluster_name    = var.name
    repo_url        = var.repo_url
    repo_branch     = var.repo_branch
    image_tag       = var.image_tag
    k3s_version     = var.k3s_version
    dynakube_mode   = var.dynakube_mode
    dt_env_url      = trimsuffix(var.dt_env_url, "/")
    helm_extra_args = var.helm_extra_args
  })
  user_data_replace_on_change = true

  # The SSM parameters must exist before cloud-init reads them.
  depends_on = [
    aws_ssm_parameter.dt_operator_token,
    aws_ssm_parameter.dt_ingest_token,
    aws_ssm_parameter.dt_api_token,
    aws_iam_role_policy.read_tokens,
  ]

  lifecycle {
    ignore_changes = [ami]
  }

  tags = { Name = var.name }
}

resource "aws_eip" "this" {
  count    = var.create_eip ? 1 : 0
  domain   = "vpc"
  instance = aws_instance.this.id
  tags     = { Name = var.name }
}

locals {
  public_ip = var.create_eip ? aws_eip.this[0].public_ip : aws_instance.this.public_ip
}
