#!/usr/bin/env python3
"""Build release assets and release notes from a patch-v7 publish directory."""

import argparse
import datetime
import hashlib
import os
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile

OVF_TEMPLATE = '''<?xml version="1.0" encoding="UTF-8"?>
<Envelope vmw:buildId="build-18663434" xmlns="http://schemas.dmtf.org/ovf/envelope/1" xmlns:cim="http://schemas.dmtf.org/wbem/wscim/1/common" xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1" xmlns:rasd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData" xmlns:vmw="http://www.vmware.com/schema/ovf" xmlns:vssd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_VirtualSystemSettingData" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <References>
    <File ovf:href="{VMDK_FILE}" ovf:id="file1" ovf:size="{FILE_SIZE}"/>
  </References>
  <DiskSection>
    <Info>Virtual disk information</Info>
    <Disk ovf:capacity="128" ovf:capacityAllocationUnits="byte * 2^20" ovf:diskId="vmdisk1" ovf:fileRef="file1" ovf:format="http://www.vmware.com/interfaces/specifications/vmdk.html#streamOptimized"/>
  </DiskSection>
  <NetworkSection>
    <Info>The list of logical networks</Info>
    <Network ovf:name="VM Network">
      <Description>The VM Network network</Description>
    </Network>
  </NetworkSection>
  <VirtualSystem ovf:id="vm">
    <Info>A virtual machine</Info>
    <Name>MikroTik_RouterOS_CHR</Name>
    <OperatingSystemSection ovf:id="100" vmw:osType="other3xLinux64Guest">
      <Info>The kind of installed guest operating system</Info>
    </OperatingSystemSection>
    <VirtualHardwareSection>
      <Info>Virtual hardware requirements</Info>
      <System>
        <vssd:ElementName>Virtual Hardware Family</vssd:ElementName>
        <vssd:InstanceID>0</vssd:InstanceID>
        <vssd:VirtualSystemIdentifier>MikroTik_RouterOS_CHR</vssd:VirtualSystemIdentifier>
        <vssd:VirtualSystemType>vmx-10</vssd:VirtualSystemType>
      </System>
      <Item>
        <rasd:AllocationUnits>hertz * 10^6</rasd:AllocationUnits>
        <rasd:Description>Number of Virtual CPUs</rasd:Description>
        <rasd:ElementName>1 virtual CPU(s)</rasd:ElementName>
        <rasd:InstanceID>1</rasd:InstanceID>
        <rasd:ResourceType>3</rasd:ResourceType>
        <rasd:VirtualQuantity>1</rasd:VirtualQuantity>
      </Item>
      <Item>
        <rasd:AllocationUnits>byte * 2^20</rasd:AllocationUnits>
        <rasd:Description>Memory Size</rasd:Description>
        <rasd:ElementName>1024MB of memory</rasd:ElementName>
        <rasd:InstanceID>2</rasd:InstanceID>
        <rasd:ResourceType>4</rasd:ResourceType>
        <rasd:VirtualQuantity>1024</rasd:VirtualQuantity>
      </Item>
      <Item>
        <rasd:Address>0</rasd:Address>
        <rasd:Description>IDE Controller</rasd:Description>
        <rasd:ElementName>ideController0</rasd:ElementName>
        <rasd:InstanceID>3</rasd:InstanceID>
        <rasd:ResourceType>5</rasd:ResourceType>
      </Item>
      <Item>
        <rasd:AddressOnParent>0</rasd:AddressOnParent>
        <rasd:ElementName>disk0</rasd:ElementName>
        <rasd:HostResource>ovf:/disk/vmdisk1</rasd:HostResource>
        <rasd:InstanceID>4</rasd:InstanceID>
        <rasd:Parent>3</rasd:Parent>
        <rasd:ResourceType>17</rasd:ResourceType>
      </Item>
      <Item>
        <rasd:AddressOnParent>1</rasd:AddressOnParent>
        <rasd:AutomaticAllocation>true</rasd:AutomaticAllocation>
        <rasd:Connection>VM Network</rasd:Connection>
        <rasd:Description>VmxNet3 ethernet adapter on &quot;VM Network&quot;</rasd:Description>
        <rasd:ElementName>ethernet0</rasd:ElementName>
        <rasd:InstanceID>5</rasd:InstanceID>
        <rasd:ResourceSubType>VmxNet3</rasd:ResourceSubType>
        <rasd:ResourceType>10</rasd:ResourceType>
        <vmw:Config ovf:required="false" vmw:key="slotInfo.pciSlotNumber" vmw:value="160"/>
        <vmw:Config ovf:required="false" vmw:key="connectable.allowGuestControl" vmw:value="true"/>
      </Item>
      <Item ovf:required="false">
        <rasd:AutomaticAllocation>false</rasd:AutomaticAllocation>
        <rasd:ElementName>video</rasd:ElementName>
        <rasd:InstanceID>6</rasd:InstanceID>
        <rasd:ResourceType>24</rasd:ResourceType>
      </Item>
      <Item ovf:required="false">
        <rasd:AutomaticAllocation>false</rasd:AutomaticAllocation>
        <rasd:ElementName>vmci</rasd:ElementName>
        <rasd:InstanceID>7</rasd:InstanceID>
        <rasd:ResourceSubType>vmware.vmci</rasd:ResourceSubType>
        <rasd:ResourceType>1</rasd:ResourceType>
      </Item>
      <vmw:Config ovf:required="false" vmw:key="firmware" vmw:value="{FIRMWARE_TYPE}"/>
    </VirtualHardwareSection>
    <AnnotationSection ovf:required="false">
      <Info>A human-readable annotation</Info>
      <Annotation>MikroTik RouterOS CHR</Annotation>
    </AnnotationSection>
  </VirtualSystem>
</Envelope>
'''

FORMATS = [
    ("Raw disk image", "img"),
    ("Open Virtual Appliance", "ova"),
    ("QEMU/KVM", "qcow2"),
    ("VirtualBox", "vdi"),
    ("Hyper-V (legacy)", "vhd"),
    ("Hyper-V", "vhdx"),
    ("VMware", "vmdk"),
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_sha(path):
    with open(path + ".sha256", "w") as f:
        f.write(f"{sha256(path)}  {os.path.basename(path)}\n")


def parse_build_time(npk_path):
    with open(npk_path, "rb") as f:
        data = f.read()
    offset = 8
    while offset + 6 <= len(data):
        part_id, size = struct.unpack_from("<HI", data, offset)
        offset += 6
        payload = data[offset:offset + size]
        offset += size
        if part_id in (0x01, 0x12) and len(payload) >= 24:
            return struct.unpack_from("<I", payload, 20)[0]
        if part_id == 0x14:
            break
    raise RuntimeError(f"no NAME_INFO/PKG_INFO build time in {npk_path}")


def zip_asset(src, dst):
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        zf.write(src, os.path.basename(src))


def make_formats(src_zip, prefix, firmware, out_dir, tmp_dir):
    print(f"==> converting {os.path.basename(src_zip)}", flush=True)
    with zipfile.ZipFile(src_zip) as zf:
        zf.extractall(tmp_dir)
    raw = os.path.join(tmp_dir, prefix + ".img")
    if not os.path.exists(raw):
        raise RuntimeError(f"{raw} missing from {src_zip}")
    for _, ext in FORMATS:
        if ext == "img":
            continue
        out = os.path.join(tmp_dir, f"{prefix}.{ext}")
        if ext == "ova":
            vmdk = os.path.join(tmp_dir, f"{prefix}-disk1.vmdk")
            subprocess.run(
                ["qemu-img", "convert", "-f", "raw", "-O", "vmdk",
                 "-o", "subformat=streamOptimized", raw, vmdk],
                check=True,
            )
            ovf = os.path.join(tmp_dir, f"{prefix}.ovf")
            with open(ovf, "w") as f:
                f.write(
                    OVF_TEMPLATE.replace("{VMDK_FILE}", os.path.basename(vmdk))
                    .replace("{FILE_SIZE}", str(os.path.getsize(vmdk)))
                    .replace("{FIRMWARE_TYPE}", firmware)
                )
            ova = os.path.join(tmp_dir, f"{prefix}.ova")
            with tarfile.open(ova, "w") as tf:
                tf.add(ovf, arcname=os.path.basename(ovf))
                tf.add(vmdk, arcname=os.path.basename(vmdk))
            os.unlink(vmdk)
            os.unlink(ovf)
            out = ova
        else:
            fmt = {"qcow2": "qcow2", "vmdk": "vmdk", "vhd": "vpc", "vhdx": "vhdx", "vdi": "vdi"}[ext]
            subprocess.run(["qemu-img", "convert", "-f", "raw", "-O", fmt, raw, out], check=True)
        zip_asset(out, os.path.join(out_dir, f"{prefix}.{ext}.zip"))
        os.unlink(out)
    os.unlink(raw)


def link(repo, tag, name):
    return f"[{name}](https://github.com/{repo}/releases/download/{tag}/{name})"


def release_body(version, arch, channel, build_ts, changelog, repo, legacy):
    tag = version if arch == "x86" else f"{version}-arm64"
    dt = datetime.datetime.fromtimestamp(build_ts, datetime.timezone.utc)
    build_time = f"{dt.strftime('%Y-%m-%d %H:%M:%S')} UTC ({build_ts})"
    lines = [
        f"**Architecture**: `{arch}`",
        f"**Channel**: `{channel}`",
        f"**Build Time**: {build_time}",
        "",
        "<details open><summary><strong>RouterOS</strong></summary>",
        "",
        "| Type | File |",
        "|------|------|",
    ]
    if arch == "x86":
        lines.append(f"| Main package | {link(repo, tag, f'routeros-{version}.npk')} |")
        lines.append(f"| Extra packages\t | {link(repo, tag, f'all_packages-x86-{version}.zip')} |")
    else:
        lines.append(f"| Main package | {link(repo, tag, f'routeros-{version}-arm64.npk')} |")
        lines.append(f"| Extra packages\t | {link(repo, tag, f'all_packages-arm64-{version}.zip')} |")
    lines += ["</details>", "", "<details open><summary><strong>Cloud Hosted Router (CHR)</strong></summary>", ""]
    if arch == "x86" and legacy:
        lines += ["| Platform | UEFI | Legacy BIOS |", "|--------|------|-------------|"]
        for label, ext in FORMATS:
            uefi = f"chr-{version}.{ext}.zip"
            bios = f"chr-{version}-legacy-bios.{ext}.zip"
            lines.append(f"| {label} | {link(repo, tag, uefi)} | {link(repo, tag, bios)} |")
    else:
        lines += ["| Platform | UEFI |", "|--------|------|"]
        for label, ext in FORMATS:
            name = f"chr-{version}-arm64.{ext}.zip" if arch == "arm64" else f"chr-{version}.{ext}.zip"
            lines.append(f"| {label} | {link(repo, tag, name)} |")
    lines += ["</details>", "", "<details><summary><strong>Changelog</strong> (click to expand)</summary>", "", "<pre>"]
    lines.append(changelog.rstrip("\n"))
    lines += ["</pre>", "</details>", "", "> ISO Image / Install Image / Netinstall are not produced by this fork's build workflow."]
    return "\n".join(lines) + "\n"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--version", required=True)
    p.add_argument("--publish-dir", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--channel", default="stable")
    args = p.parse_args()

    version = args.version
    pub = args.publish_dir
    out = args.out_dir
    x86 = os.path.join(out, "x86")
    arm = os.path.join(out, "arm64")
    os.makedirs(x86, exist_ok=True)
    os.makedirs(arm, exist_ok=True)

    x86_npk = os.path.join(pub, f"routeros-{version}.npk")
    arm_npk = os.path.join(pub, f"routeros-{version}-arm64.npk")
    build_ts = parse_build_time(x86_npk)

    for src, dst in [
        (x86_npk, x86),
        (os.path.join(pub, f"all_packages-x86-{version}.zip"), x86),
        (os.path.join(pub, f"chr-{version}.img.zip"), x86),
        (arm_npk, arm),
        (os.path.join(pub, f"all_packages-arm64-{version}.zip"), arm),
        (os.path.join(pub, f"chr-{version}-arm64.img.zip"), arm),
    ]:
        if not os.path.exists(src):
            raise SystemExit(f"missing publish file: {src}")
        shutil.copy2(src, os.path.join(dst, os.path.basename(src)))
        write_sha(os.path.join(dst, os.path.basename(src)))

    legacy = os.path.exists(os.path.join(pub, f"chr-{version}-legacy-bios.img.zip"))
    if legacy:
        src = os.path.join(pub, f"chr-{version}-legacy-bios.img.zip")
        shutil.copy2(src, os.path.join(x86, os.path.basename(src)))
        write_sha(os.path.join(x86, os.path.basename(src)))

    with tempfile.TemporaryDirectory() as tmp:
        for src, prefix, firmware, dst in [
            (os.path.join(pub, f"chr-{version}.img.zip"), f"chr-{version}", "efi", x86),
            (os.path.join(pub, f"chr-{version}-arm64.img.zip"), f"chr-{version}-arm64", "efi", arm),
        ] + ([
            (os.path.join(pub, f"chr-{version}-legacy-bios.img.zip"), f"chr-{version}-legacy-bios", "bios", x86)
        ] if legacy else []):
            make_formats(src, prefix, firmware, dst, tmp)

    for d in (x86, arm):
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".zip") and not fn.endswith(".sha256"):
                write_sha(os.path.join(d, fn))

    changelog_path = os.path.join(pub, "CHANGELOG")
    changelog = open(changelog_path).read() if os.path.exists(changelog_path) else ""
    for arch, d in [("x86", x86), ("arm64", arm)]:
        body = release_body(version, arch, args.channel, build_ts, changelog, args.repo, legacy)
        with open(os.path.join(out, f"{arch}.md"), "w") as f:
            f.write(body)
        print(arch, len(os.listdir(d)), "files in", d, flush=True)


if __name__ == "__main__":
    main()
