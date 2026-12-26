variable "base_image" {
  type = string
}
variable "base_sha256" {
  type = string
}
variable "materials" {
  type = string
}
variable "output_directory" {
  type = string
}

source "null" "runtime" {
  communicator = "none"
}

build {
  sources = ["source.null.runtime"]

  provisioner "shell-local" {
    environment_vars = [
      "NODE_ROOT=${abspath(path.root)}",
      "NODE_BASE=${abspath(var.base_image)}",
      "NODE_SHA256=${var.base_sha256}",
      "NODE_MATERIALS=${abspath(var.materials)}",
      "NODE_OUTPUT=${abspath(var.output_directory)}"
    ]
    inline = ["umask 077", "sh \"$NODE_ROOT/bundle.sh\""]
  }
}
