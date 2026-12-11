import json
import subprocess

import pytest
from PIL import Image

from dropship_desk import config
from dropship_desk.ebay import image_host


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    images = tmp_path / "data" / "products" / "B000000001" / "images"
    images.mkdir(parents=True)
    Image.new("RGB", (40, 40), "red").save(images / "01.jpg")
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "remote", "add", "origin", str(remote))
    (repo / "unrelated.txt").write_text("staged work")
    git(repo, "add", "unrelated.txt")
    return repo, remote, tmp_path / "data" / "products" / "B000000001"


def test_publishes_only_the_picture_folder_and_records_urls(setup):
    repo, remote, product = setup
    urls = image_host.host_images("B000000001", repo=repo, reachable=lambda url: True)
    assert len(urls) == 1 and urls[0].startswith(image_host.BASE_URL + "/B000000001/img-")
    assert json.loads((product / "hosted_images.json").read_text()) == urls
    pushed = git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert len(pushed) == 1 and pushed[0].startswith("listing-images/B000000001/")
    assert image_host.host_images("B000000001", repo=repo, reachable=lambda url: True) == urls


def test_unreachable_or_wrong_branch_records_nothing(setup):
    repo, _, product = setup
    with pytest.raises(ValueError, match="not reachable"):
        image_host.host_images("B000000001", repo=repo, reachable=lambda url: False)
    git(repo, "switch", "-q", "-c", "other")
    with pytest.raises(ValueError, match="main only"):
        image_host.host_images("B000000001", repo=repo, reachable=lambda url: True)
    assert not (product / "hosted_images.json").exists()
