# Offline local build. Explicitly run this file, not the entire example directory.
variable "source_image" {
  type = string
}
variable "output_directory" {
  type = string
}

source "null" "noble" {
  communicator = "none"
}

build {
  sources = ["source.null.noble"]

  provisioner "shell-local" {
    environment_vars = [
      "NODE_ROOT=${abspath(path.root)}",
      "NODE_IMAGE=${abspath(var.source_image)}",
      "NODE_OUTPUT=${abspath(var.output_directory)}"
    ]
    inline = ["umask 077", "python3 -B \"$NODE_ROOT/tests/base/build.py\" \"$NODE_IMAGE\" \"$NODE_OUTPUT\""]
  }
}
