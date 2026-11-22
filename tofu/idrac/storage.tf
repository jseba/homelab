locals {
  # Initial provisioning excludes 1VNN543 until its pending hardware is installed.
  r640_hosts = {
    for hostname, host in local.idrac_hosts : hostname => host
    if try(host.idrac_model == "R640", false) && hostname != "idrac-1VNN543"
  }

  r640_raid0_controller_id = "RAID.Integrated.1-1"
  r640_raid0_drive_ids = [
    "Disk.Bay.0:Enclosure.Internal.0-1:RAID.Integrated.1-1",
    "Disk.Bay.1:Enclosure.Internal.0-1:RAID.Integrated.1-1",
  ]
}

data "redfish_storage" "r640" {
  for_each       = local.r640_hosts
  system_id      = "System.Embedded.1"
  controller_ids = [local.r640_raid0_controller_id]

  redfish_server {
    redfish_alias = each.key
  }

  lifecycle {
    postcondition {
      condition = try(
        length(self.storage) == 1 &&
        lower(trimspace(one(self.storage).name)) == "perc h740p mini" &&
        one(self.storage).oem.dell.dell_controller.current_controller_mode == "RAID",
        false
      )
      error_message = "${each.key}: expected PERC H740P Mini controller RAID.Integrated.1-1 in RAID mode."
    }

    postcondition {
      condition = try(
        length(one(self.storage).drive_ids) == 2 &&
        length(one(self.storage).drives) == 2 &&
        toset(one(self.storage).drive_ids) == toset(local.r640_raid0_drive_ids) &&
        length(distinct(one(self.storage).drives)) == 2 &&
        alltrue([for name in one(self.storage).drives : trimspace(name) != ""]),
        false
      )
      error_message = "${each.key}: expected exactly two uniquely named disks in H740P bays 0 and 1; power on the node, refresh inventory, and inspect cabling/drive state before applying."
    }
  }
}

resource "redfish_storage_volume" "r640_raid0" {
  for_each = local.r640_hosts

  redfish_server {
    redfish_alias = each.key
  }

  system_id             = "System.Embedded.1"
  storage_controller_id = local.r640_raid0_controller_id
  volume_name           = "r640-raid0"
  raid_type             = "RAID0"
  drives                = one(data.redfish_storage.r640[each.key].storage).drives
  settings_apply_time   = "Immediate"
  volume_job_timeout    = 1200
  encrypted             = false
  read_cache_policy     = "Off"
  write_cache_policy    = "WriteThrough"
  disk_cache_policy     = "Disabled"

  depends_on = [terraform_data.catalog]

  lifecycle {
    ignore_changes = [
      capacity_bytes,
      optimum_io_size_bytes,
      volume_type,
    ]
  }
}
