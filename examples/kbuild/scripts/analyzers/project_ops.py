"""Select the kernel tree shared by validation and the external module build."""

import json
import os


def build_context():
    release = os.environ.get("TARGET_KERNEL_RELEASE") or os.uname().release
    kernel = os.environ.get("KERNEL_BUILD", f"/lib/modules/{release}/build")
    return {"environment": {"KERNEL_BUILD": kernel}, "metadata": {}}


print(json.dumps(build_context()))
