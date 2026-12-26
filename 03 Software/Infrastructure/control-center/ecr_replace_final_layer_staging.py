"""Create a staging-only RF1W image by replacing the final Docker layer.

RF1W's current ECR image has 126 layers and cannot be pulled into Docker's
overlay filesystem on CodeBuild (max-depth error). A normal 'FROM' rebuild
is not viable. This script replaces ONLY its existing final filesystem
layer with an equivalent layer plus the Control Center map files.
The manifest layer count, original CMD, ENV, USER, workdir, entrypoint and
ALL other layers remain exactly unchanged. No production image is touched.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
from urllib.request import urlopen

import boto3

REGION = "us-east-1"
REPOSITORY = "rfone-staging-foundation-web"
BASE_TAG = "control-center-20261226-r3"
BASE_IMAGE_DIGEST = "sha256:766d9736ec9e0fbdb422633629908d775b71425c79cd0101e4ea3d920880bdf2"
TARGET_TAG = "control-center-map-20261226-r1"
EXPECTED_LAYER_COUNT = 126
REPLACEMENTS = {
    "app/RF-One Web/control_center_catalog.json": "control_center_catalog.json",
    "app/RF-One Web/control_center_logic.py": "control_center_logic.py",
    "app/RF-One Web/templates/control_center.html": "control_center.html",
    "app/RF-One Web/tests/test_control_center_mapping.py": "tests/test_control_center_mapping.py",
}


def digest(blob):
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def get_blob(client, d):
    response = client.get_download_url_for_layer(
        repositoryName=REPOSITORY, layerDigest=d)
    with urlopen(response["downloadUrl"], timeout=70) as source:
        data = source.read()
    if digest(data) != d:
        raise RuntimeError("ECR blob checksum mismatch")
    return data


def replace_last_layer(original_compressed, workdir):
    old_tar = gzip.decompress(original_compressed)
    added = {name: (workdir / file).read_bytes()
             for name, file in REPLACEMENTS.items()}
    buffer = io.BytesIO()
    old_count = 0
    kept = 0
    with tarfile.open(fileobj=io.BytesIO(old_tar), mode="r:") as original, \
         tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as updated:
        for item in original:
            old_count += 1
            normalized = item.name.removeprefix("./").lstrip("/")
            if normalized in added:
                continue
            kept += 1
            updated.addfile(item, original.extractfile(item) if item.isfile() else None)
        for name, payload in added.items():
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            member.mode = 0o644
            member.uid = 0
            member.gid = 0
            member.mtime = 0
            updated.addfile(member, io.BytesIO(payload))
    output_tar = buffer.getvalue()
    with tarfile.open(fileobj=io.BytesIO(output_tar), mode="r:") as check:
        names = [x.name.removeprefix("./").lstrip("/") for x in check]
        for name, payload in added.items():
            if names.count(name) != 1:
                raise RuntimeError("Missing or duplicate replacement " + name)
            target = check.extractfile(name)
            if target is None or target.read() != payload:
                raise RuntimeError("Replacement content mismatch " + name)
    if kept + len(added) != len(names):
        raise RuntimeError("Archive entry preservation mismatch")
    return output_tar, gzip.compress(output_tar, compresslevel=6, mtime=0), {
        "original_entries": old_count, "retained_entries": kept,
        "new_or_replaced_files": list(added), "new_entry_count": len(names)}


def upload_small_blob(client, payload):
    d = digest(payload)
    upload = client.initiate_layer_upload(repositoryName=REPOSITORY)
    upload_id = upload["uploadId"]
    client.upload_layer_part(repositoryName=REPOSITORY, uploadId=upload_id,
        partFirstByte=0, partLastByte=len(payload)-1, layerPartBlob=payload)
    try:
        result = client.complete_layer_upload(repositoryName=REPOSITORY,
            uploadId=upload_id, layerDigests=[d])
        if result.get("layerDigest") != d:
            raise RuntimeError("ECR layer completion returned a different digest")
    except client.exceptions.LayerAlreadyExistsException:
        pass
    return d


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir", type=Path, required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    client = boto3.client("ecr", region_name=REGION)
    images = client.describe_images(repositoryName=REPOSITORY,
        imageIds=[{"imageTag": BASE_TAG}])["imageDetails"]
    if len(images) != 1 or images[0]["imageDigest"] != BASE_IMAGE_DIGEST:
        raise RuntimeError("Staging base image changed: refusing patch")
    response = client.batch_get_image(repositoryName=REPOSITORY,
        imageIds=[{"imageTag": BASE_TAG}],
        acceptedMediaTypes=["application/vnd.docker.distribution.manifest.v2+json"])
    if response.get("failures") or len(response.get("images", [])) != 1:
        raise RuntimeError("Cannot retrieve pinned staging manifest")
    original_manifest = json.loads(response["images"][0]["imageManifest"])
    if len(original_manifest.get("layers", [])) != EXPECTED_LAYER_COUNT:
        raise RuntimeError("Unexpected layer count; refusing patch")
    if original_manifest.get("mediaType") != "application/vnd.docker.distribution.manifest.v2+json":
        raise RuntimeError("Unexpected container manifest type")
    original_config = json.loads(get_blob(client, original_manifest["config"]["digest"]))
    if len(original_config["rootfs"]["diff_ids"]) != EXPECTED_LAYER_COUNT:
        raise RuntimeError("Config diff IDs do not match layers")
    # Keep the running container's entire app/runtime configuration unchanged.
    start_config = original_config.get("config", {})
    if start_config.get("User") != "rfone":
        raise RuntimeError("Unexpected staging service runtime user")
    if start_config.get("WorkingDir") != "/app/RF-One Web":
        raise RuntimeError("Unexpected staging service workdir")
    if not start_config.get("Cmd"):
        raise RuntimeError("Missing staging startup command")

    old_last_layer = get_blob(client, original_manifest["layers"][-1]["digest"])
    uncompressed, compressed, stat = replace_last_layer(old_last_layer, args.workdir)
    new_config = json.loads(json.dumps(original_config))
    new_config["rootfs"]["diff_ids"][-1] = digest(uncompressed)
    config_blob = json.dumps(new_config, separators=(",", ":"), ensure_ascii=False).encode()
    new_manifest = json.loads(json.dumps(original_manifest))
    new_manifest["layers"][-1]["digest"] = digest(compressed)
    new_manifest["layers"][-1]["size"] = len(compressed)
    new_manifest["config"]["digest"] = digest(config_blob)
    new_manifest["config"]["size"] = len(config_blob)
    if new_manifest["layers"][:-1] != original_manifest["layers"][:-1]:
        raise RuntimeError("Earlier layers changed")
    assert new_config["config"] == original_config["config"]
    print(json.dumps({
        "step": "VALIDATED_STAGING_MAP_LAYER",
        "base_digest": BASE_IMAGE_DIGEST,
        "layer_count": EXPECTED_LAYER_COUNT,
        "new_last_layer_digest": digest(compressed),
        "new_config_digest": digest(config_blob),
        "archive_stats": stat
    }, ensure_ascii=False))

    if not args.publish:
        print("DRY_RUN_PASS — no image published")
        return
    layer_id = upload_small_blob(client, compressed)
    config_id = upload_small_blob(client, config_blob)
    if layer_id != new_manifest["layers"][-1]["digest"] or config_id != new_manifest["config"]["digest"]:
        raise RuntimeError("Uploaded ECR digest mismatch")
    manifest_content = json.dumps(new_manifest, separators=(",", ":"))
    stored = client.put_image(repositoryName=REPOSITORY, imageTag=TARGET_TAG,
        imageManifest=manifest_content,
        imageManifestMediaType="application/vnd.docker.distribution.manifest.v2+json")
    published_digest = stored.get("image", {}).get("imageId", {}).get("imageDigest")
    if not published_digest:
        raise RuntimeError("PutImage returned no image digest")
    readback = client.batch_get_image(repositoryName=REPOSITORY,
        imageIds=[{"imageTag": TARGET_TAG}])["images"]
    returned_manifest = json.loads(readback[0]["imageManifest"])
    if (len(returned_manifest["layers"]) != EXPECTED_LAYER_COUNT
            or returned_manifest["config"]["digest"] != digest(config_blob)
            or returned_manifest["layers"][-1]["digest"] != digest(compressed)):
        raise RuntimeError("Published manifest differs from validated version")
    print(json.dumps({"step": "PUBLISHED_STAGING_IMAGE",
                      "tag": TARGET_TAG, "image_digest": published_digest,
                      "layer_count": EXPECTED_LAYER_COUNT}, ensure_ascii=False))


if __name__ == "__main__":
    main()
