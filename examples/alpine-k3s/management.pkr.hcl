# Local BIOS image assembly. No platform account, VM, mounts or SSH.
# First run python3 management/prepare.py fetch --inputs /absolute/offline
# Then packer build -var inputs=/absolute/offline -var bundle=/approved/bundle -var output=/new/dir management.pkr.hcl
variable "inputs" {
  type        = string
  description = "Absolute path to the verified offline base cache"
}

variable "bundle" {
  type        = string
  description = "Absolute path to the verified offline management bundle"
}

variable "output" {
  type        = string
  description = "Absolute path to a new output directory"
}

source "null" "management" {
  communicator = "none"
}

build {
  sources = ["source.null.management"]
  provisioner "shell-local" {
    env = {
      BASE_DIR    = path.root
      BASE_INPUTS = var.inputs
      BUNDLE      = var.bundle
      BASE_OUTPUT = var.output
    }
    inline = ["python3 \"$BASE_DIR/management/prepare.py\" build --inputs \"$BASE_INPUTS\" --bundle \"$BUNDLE\" --output \"$BASE_OUTPUT\""]
  }
}
