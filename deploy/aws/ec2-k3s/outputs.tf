output "instance_id" {
  description = "EC2 instance ID."
  value       = aws_instance.this.id
}

output "public_ip" {
  description = "Public IP of the demo host."
  value       = local.public_ip
}

output "portal_url" {
  description = "Customer portal (gateway 8000)."
  value       = "http://${local.public_ip}/"
}

output "agents_url" {
  description = "Call-center console (gateway 8001)."
  value       = "http://${local.public_ip}:8081/"
}

output "underwriters_url" {
  description = "Underwriter console (gateway 8002)."
  value       = "http://${local.public_ip}:8082/"
}

output "control_panel_url" {
  description = "Feature flags / problem control panel (gateway 8003)."
  value       = "http://${local.public_ip}:8083/"
}

output "locust_url" {
  description = "Locust UI."
  value       = "http://${local.public_ip}:8089/"
}

output "host_routed_urls" {
  description = "The same apps on port 80, routed by host name (works where 8081-8089 are blocked, e.g. on the corporate VPN)."
  value = {
    for k in ["portal", "agents", "underwriting", "control", "locust"] :
    k => "http://${k}.${replace(local.public_ip, ".", "-")}.sslip.io/"
  }
}

output "ssm_session_command" {
  description = "Shell on the instance without SSH."
  value       = "aws ssm start-session --region ${var.aws_region} --target ${aws_instance.this.id}"
}

output "ssh_command" {
  description = "SSH command (only if ssh_public_key_path or key_name is set)."
  value = (
    local.key_name == null ? "n/a (no key pair; use ssm_session_command)" :
    var.ssh_public_key_path != "" ? "ssh -i ${trimsuffix(pathexpand(var.ssh_public_key_path), ".pub")} ubuntu@${local.public_ip}" :
    "ssh ubuntu@${local.public_ip}"
  )
}

output "bootstrap_log" {
  description = "Follow the installation (5-15 minutes after apply)."
  value       = "sudo tail -f /var/log/lakeside-bootstrap.log"
}

output "ingress_sources" {
  description = "Source CIDRs allowed through the security group, with where each comes from."
  value       = local.ingress_sources
}
