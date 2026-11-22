resource "redfish_bios" "r640" {
  for_each = local.r640_hosts

  redfish_server {
    redfish_alias = each.key
  }
  system_id           = "System.Embedded.1"
  settings_apply_time = "OnReset"
  reset_type          = "ForceRestart"
  reset_timeout       = 600
  bios_job_timeout    = 1800

  attributes = {
    HttpDev1EnDis        = "Enabled"
    HddPlaceholder      = "Enabled"
    PxeDev1EnDis         = "Disabled"
    HttpDev1Interface    = local.r640_boot_nic
    HttpDev1Protocol     = "IPv4"
    HttpDev1DhcpEnDis    = "Enabled"
    HttpDev1DnsDhcpEnDis = "Enabled"
    HttpDev1VlanEnDis    = "Disabled"
    HttpDev1Uri          = ""
  }

  depends_on = [terraform_data.catalog]
}
