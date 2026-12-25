"""Local Linux deployment operator. No Docker socket is exposed to the application."""

import argparse
import copy
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from storage_probe import StorageError, populated, require, verify_tar

PROBE = (ROOT / "scripts/storage_probe.py").read_bytes()
LABEL = "ai.kanzler.application"
PROJECT = "com.docker.compose.project"
HEALTH = (
    "import json,urllib.request; "
    "assert json.load(urllib.request.urlopen('http://127.0.0.1:8000/api/health',timeout=5))['status']=='ok'"
)
RESERVE = 512 * 1024**2
BACKUP_FILES = ("runtime.enc", "image.tar", "data.tar")
STATE = Path.home() / ".local/state/kanzler-ai"


class Failure(Exception):
    """Only fixed, public diagnostic messages are shown to the operator."""


def command(args, error, *, input=None, stdin=None, stdout=None):
    try:
        result = subprocess.run(
            args,
            input=input,
            stdin=stdin,
            stdout=stdout or subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return result.stdout or b""
    except (OSError, subprocess.CalledProcessError):
        raise Failure(error) from None


def docker(*args, **kwargs):
    return command(
        ["docker", *args], kwargs.pop("error", "Ошибка Docker при выполнении " + args[0]), **kwargs
    )


def engine():
    endpoint = os.getenv("DOCKER_HOST")
    if not endpoint or os.getenv("DOCKER_CONTEXT"):
        endpoint = json.loads(docker("context", "inspect"))[0]["Endpoints"]["docker"]["Host"]
    require(endpoint.startswith("unix://"), "Нужен локальный Docker Engine Linux через Unix socket")
    version = json.loads(docker("version", "--format", "{{json .Server}}"))
    require(version["Os"] == "linux" and re.fullmatch(r"1\.\d+", version["ApiVersion"]), "Нужен Docker Linux")
    return endpoint[7:], version["ApiVersion"]


def create(name, config):
    # Use the local Engine to carry the actual environment, mounts and networking
    # without writing secrets to command lines, logs or an intermediate Compose file.
    path, version = engine()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(path)
        api = http.client.HTTPConnection("localhost")
        api.sock = sock
        api.request(
            "POST",
            f"/v{version}/containers/create?name={quote(name, safe='')}",
            json.dumps(config).encode(),
            {"Content-Type": "application/json"},
        )
        with api.getresponse() as response:
            require(response.status == 201, "Docker не создал контейнер с прежними параметрами")
            return json.load(response)["Id"]


def inspect(identifier):
    return json.loads(docker("container", "inspect", identifier))[0]


def containers():
    ids = docker("ps", "-aq", "--no-trunc").decode().split()
    return json.loads(docker("container", "inspect", *ids)) if ids else []


def is_app(item):
    cfg = item["Config"]
    return (cfg.get("Labels") or {}).get(LABEL) == "platform" or (
        cfg.get("WorkingDir") == "/app"
        and "app.main:app" in (cfg.get("Cmd") or [])
        and "KANZLER_DATA_DIR=/data" in cfg.get("Env", [])
    )


def discover(items, name=None):
    found = [c for c in items if is_app(c) and (not name or c["Name"] == "/" + name or c["Id"] == name)]
    require(
        len(found) == 1, "Установка не найдена однозначно. Проверьте docker ps -a и укажите --container ИМЯ"
    )
    return found[0]


def storage(item):
    mounts = [m for m in item["Mounts"] if m["Destination"] == "/data"]
    require(len(mounts) == 1, "Нет постоянного /data. Сначала сохраните данные прежнего контейнера")
    mount = mounts[0]
    require(mount["Type"] in ("volume", "bind") and mount["RW"], "Нужен доступный для записи том или каталог")
    require(
        not any(
            m["Destination"].startswith("/data/")
            or m["Destination"] in ("/", "/app")
            or m["Destination"].startswith("/app/")
            for m in item["Mounts"]
        ),
        "Вложенное монтирование или подмена приложения требует проверки администратора",
    )
    return mount


def location(mount):
    return mount["Name"] if mount["Type"] == "volume" else mount["Source"]


def overlaps(a, b):
    a, b = Path(a).resolve(), Path(b).resolve()
    return a == b or a in b.parents or b in a.parents


def check_mounts(item, others):
    data = storage(item)
    host = item["HostConfig"]
    require(
        not any((m.get("VolumeOptions") or {}).get("Subpath") for m in host.get("Mounts") or []),
        "Подкаталог тома требует отдельного плана",
    )
    require(
        not host.get("AutoRemove")
        and not host.get("VolumesFrom")
        and not host.get("Privileged")
        and not host.get("Links")
        and not host.get("NetworkMode", "").startswith("container:"),
        "Автоудаление, привилегии или зависимость от другого контейнера требуют отдельного плана",
    )
    for m in item["Mounts"]:
        require(m["Type"] in ("bind", "volume"), "Неподдерживаемый тип монтирования")
        if m["Type"] == "volume":
            info = json.loads(docker("volume", "inspect", m["Name"]))[0]
            require(info["Mountpoint"] == m["Source"], "Изменился источник тома")
            if m == data:
                require(
                    info["Driver"] == "local" and not info.get("Options"),
                    "Нужен обычный локальный том данных",
                )
        else:
            require(Path(m["Source"]).exists(), "Отсутствует каталог или файл на хосте")
    for other in others:
        if other["Id"] != item["Id"] and any(
            m.get("Source") and overlaps(m["Source"], data["Source"]) for m in other["Mounts"]
        ):
            raise Failure("Хранилище подключено к нескольким контейнерам. Проверьте их вручную")
    for network in item["NetworkSettings"]["Networks"]:
        docker("network", "inspect", network, error="Исходная сеть недоступна")
    return data


def config_for(item, image, replacement=None):
    cfg = copy.deepcopy(item["Config"])
    host = copy.deepcopy(item["HostConfig"])
    cfg["Image"] = image
    cfg["Labels"] = cfg.get("Labels") or {}
    cfg["Labels"][LABEL] = "platform"
    if PROJECT in cfg["Labels"]:
        cfg["Labels"]["com.docker.compose.image"] = image
    if cfg.get("Hostname") == item["Id"][:12]:
        cfg["Hostname"] = ""
    # Keep declared options, but pin actual sources even for originally anonymous volumes.
    mounts = {m["Target"]: m for m in host.pop("Mounts", None) or []}
    binds = host.pop("Binds", None) or []
    host["Binds"] = []
    host["Mounts"] = []
    for m in item["Mounts"]:
        target = m["Destination"]
        src = location(m)
        source = replacement if replacement and target == "/data" else src
        existing = next(
            (b for b in binds if b == src + ":" + target or b.startswith(src + ":" + target + ":")), None
        )
        if existing:
            host["Binds"].append(source + existing[len(src) :])
        else:
            spec = mounts.get(target, {"Type": m["Type"], "Target": target, "ReadOnly": not m["RW"]})
            spec["Source"] = source
            if spec["Type"] == "volume":
                spec["VolumeOptions"] = {**(spec.get("VolumeOptions") or {}), "NoCopy": True}
            else:
                spec["BindOptions"] = {**(spec.get("BindOptions") or {}), "CreateMountpoint": False}
            host["Mounts"].append(spec)
    host["RestartPolicy"] = {"Name": "no", "MaximumRetryCount": 0}
    for key, ports in (item["NetworkSettings"].get("Ports") or {}).items():
        if ports and (
            host.get("PublishAllPorts")
            or any(
                not p.get("HostPort") or p["HostPort"] == "0"
                for p in (host.get("PortBindings") or {}).get(key, [])
            )
        ):
            host["PortBindings"] = host.get("PortBindings") or {}
            host["PortBindings"][key] = ports
    cfg["HostConfig"] = host
    cfg["NetworkingConfig"] = {
        "EndpointsConfig": {
            name: {
                k: point[k]
                for k in ("Aliases", "IPAMConfig", "Links", "DriverOpts", "GwPriority")
                if point.get(k)
            }
            for name, point in item["NetworkSettings"]["Networks"].items()
        }
    }
    return cfg


def probe(item, action, *args):
    raw = docker(
        "exec",
        "-i",
        item["Id"],
        "python",
        "-I",
        "-",
        action,
        *args,
        input=PROBE,
        error="Не пройдена проверка базы, прав, файлов подключения или прежних данных",
    )
    return json.loads(raw) if raw else None


def wait_idle(item, timeout):
    deadline = time.monotonic() + timeout
    while not probe(item, "idle"):
        require(time.monotonic() < deadline, "Не завершились операции. Повторите после завершения")
        time.sleep(5)


def wait_healthy(identifier, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        item = inspect(identifier)
        require(item["State"]["Running"], "Приложение завершилось при запуске или миграции")
        try:
            docker("exec", identifier, "python", "-I", "-c", HEALTH)
            return item
        except Failure:
            time.sleep(3)
    raise Failure("Истекло время ожидания /api/health")


def check_space(target, size, free, image_size):
    require(free > RESERVE + size, "Недостаточно места в /data для миграции")
    require(
        shutil.disk_usage(target).free > RESERVE + image_size * 2 + size * 3,
        "Недостаточно места для копии, проверки SQLite и предыдущего образа",
    )


def verify_release(root):
    manifest = json.loads((root / "RELEASE.json").read_bytes())
    require(manifest["format"] == 2, "Нужен новый комплект поставки")
    for entry in manifest["files"]:
        path = root / entry["path"]
        require(
            path.resolve() == path
            and root in path.parents
            and path.is_file()
            and path.stat().st_size == entry["bytes"]
            and file_digest(path) == entry["sha256"],
            "Проверка состава поставки не пройдена",
        )
    lines = (root / ".dockerignore").read_text().splitlines()
    require(
        lines[1:4] == ["**", "!.dockerignore", "!RELEASE.json"]
        and lines[0] == "# KANZLER AI sha256 " + manifest["build_sha256"]
        and lines[4:] == sorted("!" + e["path"] for e in manifest["files"] if e["path"] != ".dockerignore"),
        "Контрольный список не совпадает с манифестом",
    )


def build():
    verify_release(ROOT)
    tag = "kanzler-ai:build-" + secrets.token_hex(8)
    print("Проверяем комплект и собираем новый образ до остановки", flush=True)
    docker(
        "build",
        "--tag",
        tag,
        str(ROOT),
        stdout=subprocess.DEVNULL,
        error="Ошибка сборки Docker. Проверьте доступ к реестрам, место и контрольные суммы",
    )
    image = json.loads(docker("image", "inspect", tag))[0]
    require(image["Config"]["Labels"].get(LABEL) == "platform", "Неожиданный образ")
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "python",
        image["Id"],
        "scripts/package_release.py",
        "--check",
        error="Собранный образ не прошел проверку поставки",
    )
    return image["Id"]


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def runtime(data, key, *, decrypt=False):
    # Keep Docker inspect (including Env) private even if the backup is moved.
    return command(
        [
            "openssl",
            "enc",
            "-aes-256-cbc",
            "-pbkdf2",
            "-iter",
            "200000",
            "-pass",
            "file:" + str(key),
            "-d" if decrypt else "-e",
        ],
        "Не удалось защитить или прочитать параметры запуска",
        input=data,
    )


def record(folder, stage):
    print(stage, flush=True)
    if folder:
        with (folder / "status.log").open("a", encoding="utf8") as log:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), stage, file=log)


def seal(folder, key):
    payload = json.dumps(
        {"format": 1, "sha256": {n: file_digest(folder / n) for n in BACKUP_FILES}}, sort_keys=True
    ).encode()
    (folder / "checksums.json").write_bytes(payload)
    return hmac.digest(key.read_bytes(), payload, "sha256")


def validated(folder, key):
    require(
        not folder.is_symlink() and key.is_file() and not key.is_symlink(),
        "Нет защищенного ключа восстановления",
    )
    payload = (folder / "checksums.json").read_bytes()
    require(
        hmac.compare_digest(
            hmac.digest(key.read_bytes(), payload, "sha256"), (folder / "READY").read_bytes()
        ),
        "Не подтверждена целостность манифеста копии",
    )
    meta = json.loads(payload)
    require(meta["format"] == 1 and set(meta["sha256"]) == set(BACKUP_FILES), "Неизвестный формат копии")
    for n, expected in meta["sha256"].items():
        require(not (folder / n).is_symlink() and file_digest(folder / n) == expected, "Поврежден файл " + n)
    return json.loads(runtime((folder / "runtime.enc").read_bytes(), key, decrypt=True))


def prepare_backup(folder, key, item):
    folder.mkdir(mode=0o700)
    with key.open("xb") as stream:
        stream.write(secrets.token_hex(48).encode())
        stream.flush()
        os.fsync(stream.fileno())
    (folder / "runtime.enc").write_bytes(runtime(json.dumps(item).encode(), key))
    require(
        json.loads(runtime((folder / "runtime.enc").read_bytes(), key, decrypt=True)) == item,
        "Ошибка проверки параметров запуска",
    )
    with (folder / "image.tar").open("xb") as stream:
        docker("image", "save", item["Image"], stdout=stream, error="Ошибка сохранения предыдущего образа")
    verify_image(folder / "image.tar", item["Image"])


def verify_image(path, identifier):
    with tarfile.open(path, "r:") as archive:
        names = set(archive.getnames())
        require("manifest.json" in names, "Отсутствует манифест образа Docker")
        for image in json.load(archive.extractfile("manifest.json")):
            if image["Config"] in names and set(image["Layers"]) <= names:
                config = archive.extractfile(image["Config"]).read()
                if "sha256:" + hashlib.sha256(config).hexdigest() == identifier:
                    return
    raise Failure("Не подтвержден состав сохраненного образа Docker")


def check_transfer(path):
    with path.open("r+b") as stream:
        require(stream.seek(0, 2) > 32, "Копия пуста")
        stream.seek(-32, 2)
        expected = stream.read(32)
        stream.truncate(stream.tell() - 32)
    require(
        hmac.compare_digest(file_digest(path), expected.hex()), "Контрольная сумма потока копии не совпала"
    )


def archive(folder, key, item, state):
    record(folder, "Приложение остановлено. Копируем все файлы и проверяем SQLite вместе с WAL")
    with (folder / "data.tar").open("xb") as stream:
        docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--user",
            "0:0",
            "--volumes-from",
            item["Id"] + ":ro",
            "--entrypoint",
            "python",
            item["Image"],
            "-I",
            "-c",
            PROBE.decode(),
            "archive",
            stdout=stream,
            error="Сбой чтения тома или записи резервной копии",
        )
    check_transfer(folder / "data.tar")
    previous = verify_tar(folder / "data.tar", expected=state)
    signature = seal(folder, key)
    for name in (*BACKUP_FILES, "checksums.json"):
        with (folder / name).open("rb") as stream:
            os.fsync(stream.fileno())
    with (folder / "READY").open("xb") as stream:
        stream.write(signature)
        stream.flush()
        os.fsync(stream.fileno())
    validated(folder, key)
    record(folder, "Резервная копия проверена")
    return previous


def check_source(item, external_check=None):
    env = dict(row.split("=", 1) for row in item["Config"]["Env"])
    require(
        env.get("KANZLER_DATA_DIR") == "/data", "Нестандартный каталог данных. Нужна проверка администратора"
    )
    if (
        env.get("KANZLER_DATABASE_URL", "sqlite:////data/database/platform.db")
        != "sqlite:////data/database/platform.db"
    ):
        require(
            not env["KANZLER_DATABASE_URL"].startswith("sqlite"), "Нестандартный путь SQLite вне штатной базы"
        )
        probe(item, "external")
        if external_check:
            require(Path(external_check).is_absolute(), "Нужен абсолютный путь к проверке копии внешней БД")
            command(
                [external_check, item["Name"].lstrip("/")],
                "Проверка копии внешней БД не пройдена",
                stdout=subprocess.DEVNULL,
            )
            raise Failure(
                "Подключение и проверка резервирования внешней БД прошли. Для смены версии требуется согласованное восстановление внешней БД и тома администратором"
            )
        raise Failure(
            "Внешняя БД доступна. Нет подтвержденной согласованной копии и плана восстановления БД. Замена запрещена"
        )
    require(item["State"]["Running"], "Установка остановлена. Проверьте ее состояние перед обновлением")
    state = probe(item, "state")
    require(populated(state), "Нет признаков прежних рабочих данных. Проверьте исходный том")
    return state


def stop(identifier):
    # Do not let the daemon send SIGKILL after a fixed timeout during a graceful shutdown.
    docker("stop", "--time", "-1", identifier, error="Не удалось штатно остановить контейнер")
    state = inspect(identifier)["State"]
    require(
        not state["Running"] and state["ExitCode"] in (0, 143) and not state.get("OOMKilled"),
        "Нештатное завершение. Проверьте состояние установки",
    )


def restart_policy(item):
    policy = item["HostConfig"]["RestartPolicy"]
    name = policy["Name"] or "no"
    if name == "on-failure" and policy.get("MaximumRetryCount"):
        name += ":" + str(policy["MaximumRetryCount"])
    return name


def mount_map(item):
    return {m["Destination"]: (m["Type"], location(m), m["RW"]) for m in item["Mounts"]}


def check_layer(item):
    # The stopped container object will be replaced. Never discard unmounted application files.
    for line in docker("diff", item["Id"]).decode().splitlines():
        path = line[2:]
        require(
            path in ("/tmp", "/run", "/data") or path.startswith(("/tmp/", "/run/")),
            "Есть изменения вне постоянного хранилища. Сохраните слой контейнера и проверьте его",
        )


def replace(item, current, image, previous, timeout, folder, replacement=None):
    name = item["Name"].lstrip("/")
    target = config_for(item, image, replacement)
    staging = "kanzler-stage-" + secrets.token_hex(8)
    new_id = create(staging, target)
    record(folder, "Создан новый контейнер " + new_id[:12])
    created = inspect(new_id)
    expected = mount_map(item)
    if replacement:
        expected["/data"] = (storage(item)["Type"], replacement, True)
    require(
        mount_map(created) == expected and created["Image"] == image, "Не совпадают монтирования или образ"
    )
    require(
        dict(e.split("=", 1) for e in item["Config"]["Env"]).items()
        <= dict(e.split("=", 1) for e in created["Config"]["Env"]).items(),
        "Изменились переменные окружения",
    )
    # Check the candidate's actual mount as the service user before starting any migrations.
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--user",
        created["Config"].get("User") or "0",
        "--volumes-from",
        new_id,
        "--entrypoint",
        "python",
        image,
        "-I",
        "-c",
        PROBE.decode(),
        "check",
        json.dumps(previous),
        error="Новый контейнер не подтвердил доступ к исходным данным",
    )
    if current:
        require(not inspect(current["Id"])["State"]["Running"], "Старый контейнер снова запущен")
        # Only the stopped container object, never -v, never the old image.
        docker("container", "rm", current["Id"], error="Не удалось заменить остановленный контейнер")
    docker("rename", new_id, name)
    try:
        docker("start", new_id)
        active = wait_healthy(new_id, timeout)
        require(
            active["NetworkSettings"].get("Ports") == item["NetworkSettings"].get("Ports"),
            "Изменились опубликованные порты",
        )
        require(
            set(active["NetworkSettings"]["Networks"]) == set(item["NetworkSettings"]["Networks"]),
            "Состав сетей изменился",
        )
        probe(active, "check", json.dumps(previous))
        docker("update", "--restart", restart_policy(item), new_id)
        record(folder, "Проверены запуск, настройки, рабочие данные, история и публикация")
    except BaseException:
        record(folder, "Приемка не пройдена. Останавливаем новую версию. Для отката используйте restore.sh")
        docker("stop", "--time", "-1", new_id)
        raise


def update(item, others, folder, key, timeout, *, backup_only=False):
    data = check_mounts(item, others)
    require(
        not overlaps(data["Source"], folder)
        and not overlaps(data["Source"], key)
        and not overlaps(ROOT, folder),
        "Каталог копий должен быть вне приложения и рабочего хранилища",
    )
    state = check_source(item)
    print(
        "Контейнер",
        item["Name"],
        "проект",
        (item["Config"].get("Labels") or {}).get(PROJECT, "docker run"),
        "образ",
        item["Image"][:19],
        "хранилище",
        data["Type"],
        location(data),
        "операций",
        state["jobs"],
        "файлов",
        state["files"],
        "витрина",
        state.get("publication", "нет"),
        flush=True,
    )
    size = json.loads(docker("image", "inspect", item["Image"]))[0]["Size"]
    check_space(folder.parent, state["bytes"], state["free"], size)
    image = None if backup_only else build()
    check_space(folder.parent, state["bytes"], state["free"], size)
    prepare_backup(folder, key, item)
    record(folder, "Параметры и предыдущий образ сохранены. Ожидаем завершения операций")
    wait_idle(item, timeout)
    live = inspect(item["Id"])
    require(
        live["Name"] == item["Name"]
        and live["Config"] == item["Config"]
        and live["HostConfig"] == item["HostConfig"]
        and mount_map(live) == mount_map(item),
        "Параметры изменились. Запустите проверку заново",
    )
    check_mounts(live, containers())
    stop(item["Id"])
    try:
        previous = archive(folder, key, item, state)
        if not backup_only:
            check_layer(item)
    except BaseException:
        record(folder, "Замена не начиналась. Возвращаем исходный контейнер")
        docker("start", item["Id"])
        raise
    if backup_only:
        docker("start", item["Id"])
        probe(wait_healthy(item["Id"], timeout), "check", json.dumps(previous))
        return
    record(folder, "Начинаем замену. Возврат после миграции только из копии")
    try:
        replace(item, item, image, previous, timeout, folder)
    except BaseException:
        # The original container is removed before starting the new one. Its exact
        # ID can only still exist if no new application code has run.
        if any(c["Id"] == item["Id"] and not c["State"]["Running"] for c in containers()):
            record(folder, "Миграции не запускались. Возвращаем исходный экземпляр")
            docker("start", item["Id"])
        raise


def new_volume(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", name), "Проверьте имя нового тома")
    require(
        name not in docker("volume", "ls", "-q").decode().split(), "Том уже существует. Установка остановлена"
    )
    token = secrets.token_hex(16)
    docker("volume", "create", "--label", "ai.kanzler.created=" + token, name)
    info = json.loads(docker("volume", "inspect", name))[0]
    require((info.get("Labels") or {}).get("ai.kanzler.created") == token, "Том создан другим процессом")
    return name


def restore(folder, key, items, timeout):
    item = validated(folder, key)
    require(is_app(item), "Копия другого приложения")
    previous = verify_tar(folder / "data.tar")
    current = next((c for c in items if c["Name"] == item["Name"]), None)
    data = storage(item)
    if current:
        require(
            is_app(current) and mount_map(current) == mount_map(item), "Под этим именем уже другая установка"
        )
    for m in item["Mounts"]:
        if m["Destination"] != "/data":
            if m["Type"] == "volume":
                docker("volume", "inspect", m["Name"])
            else:
                require(Path(m["Source"]).exists(), "Недоступно дополнительное монтирование")
    for network in item["NetworkSettings"]["Networks"]:
        docker("network", "inspect", network, error="Для восстановления нужна прежняя сеть")
    docker("image", "load", "--input", str(folder / "image.tar"), stdout=subprocess.DEVNULL)
    image = item["Image"]
    docker("image", "inspect", image)
    token = secrets.token_hex(8)
    if data["Type"] == "bind":
        target = Path(data["Source"]).with_name("kanzler-restored-" + token)
        target.mkdir(mode=0o700)
        source = str(target)
    else:
        source = new_volume("kanzler-restored-" + token)
    print("Новое хранилище для восстановления", source, flush=True)
    require("," not in source, "Неподдерживаемое имя каталога")
    mount = "type=" + data["Type"] + ",src=" + source + ",dst=/data"
    if data["Type"] == "volume":
        mount += ",volume-nocopy"
    with (folder / "data.tar").open("rb") as stream:
        docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--user",
            "0:0",
            "--mount",
            mount,
            "--entrypoint",
            "python",
            image,
            "-I",
            "-c",
            PROBE.decode(),
            "restore",
            stdin=stream,
            error="Ошибка распаковки. Исходное хранилище сохранено",
        )
    if current:
        check_layer(current)
        if current["State"]["Running"]:
            wait_idle(current, timeout)
            stop(current["Id"])
    replace(item, current, image, previous, timeout, folder, source)


def install(items, volume, port, timeout):
    require(not any(is_app(c) for c in items), "Найдена установка KANZLER AI. Используйте update.sh")
    require(1 <= port <= 65535, "Недопустимый порт")
    require(
        volume not in docker("volume", "ls", "-q").decode().split(),
        "Том существует. Проверьте прежнюю установку",
    )
    image = build()
    new_volume(volume)
    identifier = (
        docker(
            "create",
            "--name",
            "kanzler-ai",
            "--mount",
            "type=volume,src=" + volume + ",dst=/data",
            "-p",
            f"127.0.0.1:{port}:8000",
            "-e",
            "KANZLER_ALLOW_UPDATE_EXPORT=1",
            "--health-cmd",
            'python -I -c "' + HEALTH + '"',
            "--health-start-period",
            "2m",
            "--stop-timeout",
            "120",
            image,
        )
        .decode()
        .strip()
    )
    docker("start", identifier)
    probe(wait_healthy(identifier, timeout), "state")
    docker("update", "--restart", "unless-stopped", identifier)
    print("Откройте http://127.0.0.1:" + str(port))


def main():
    parser = argparse.ArgumentParser(description="KANZLER AI")
    parser.add_argument("action", choices=["install", "update", "backup", "restore"])
    parser.add_argument("snapshot", nargs="?", type=Path)
    parser.add_argument("--container")
    parser.add_argument("--backup-dir", type=Path, default=Path.home() / "kanzler-backups")
    parser.add_argument("--volume")
    parser.add_argument("--port", type=int)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument(
        "--external-check", help="Проверка копии внешней БД администратором в режиме --inspect"
    )
    args = parser.parse_args()
    require(sys.platform == "linux" and sys.version_info >= (3, 9), "Нужен Linux и Python 3.9+")
    os.umask(0o077)
    engine()
    require(not args.external_check or args.inspect, "Для внешней проверки нужен --inspect")
    require(
        args.timeout > 0 and ((args.snapshot is not None) == (args.action == "restore")),
        "Проверьте параметры запуска",
    )
    require(
        (args.volume is None and args.port is None) or args.action == "install",
        "При обновлении том и порт берутся из контейнера",
    )
    require(
        not (args.container or args.inspect) or args.action in ("backup", "update"),
        "Проверьте параметры запуска",
    )
    # Serialize operations even when started from different release directories.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as lock:
        lock.bind("\0kanzler-ai-maintenance")
        items = containers()
        if args.action == "install":
            require(args.confirm, "Для первой установки укажите --confirm")
            install(items, args.volume or "kanzler-data", args.port or 8000, args.timeout)
            return
        if args.action == "restore":
            require(args.confirm, "Укажите путь к проверенной копии и --confirm")
            restore(args.snapshot, STATE / (args.snapshot.name + ".key"), items, args.timeout)
            return
        item = discover(items, args.container)
        data = storage(item)
        if args.inspect:
            print(
                "Контейнер",
                item["Name"],
                "образ",
                item["Image"][:19],
                "проект",
                (item["Config"].get("Labels") or {}).get(PROJECT, "docker run"),
                "источник /data",
                data["Type"],
                location(data),
            )
            check_mounts(item, items)
            state = check_source(item, args.external_check)
            print(
                "Операций",
                state["jobs"],
                "файлов",
                state["files"],
                "витрина",
                state.get("publication", "нет"),
            )
            return
        base = args.backup_dir.resolve()
        require(
            not overlaps(data["Source"], base)
            and not overlaps(data["Source"], STATE)
            and not overlaps(ROOT, base),
            "Выберите отдельный каталог резервных копий",
        )
        for path in (STATE, base):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            require(
                path.is_dir()
                and not path.is_symlink()
                and path.stat().st_uid == os.geteuid()
                and not path.stat().st_mode & 0o077,
                "Каталог копий и ключей должен быть личным с правами 700",
            )
        name = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(6)
        folder = base / name
        key = STATE / (name + ".key")
        print("Каталог копии", folder, flush=True)
        try:
            update(item, items, folder, key, args.timeout, backup_only=args.action == "backup")
        except BaseException as exc:
            if folder.is_dir():
                record(folder, "Ошибка. " + public_error(exc))
            raise


def public_error(exc):
    if isinstance(exc, (StorageError, Failure)):
        return str(exc)
    return "Операция прервана. Проверьте доступ, место, состояние Docker, блокировку и последнюю стадию."


if __name__ == "__main__":
    try:
        main()
        print("Проверки завершены успешно")
    except (
        Failure,
        sqlite3.Error,
        tarfile.TarError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OSError,
        http.client.HTTPException,
        KeyboardInterrupt,
    ) as error:
        sys.exit(public_error(error))
