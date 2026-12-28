"""Synpan's local session, handoff positions and single-order state machine."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import stat
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, parse, request

from . import xml_reader

SELECT = "system/subject/set/current/work/cell"
CELL = "system/subject/checkCurrentWorkCell"
OVERVIEW = "equipment/equipment/runningOverview"
RUNNING = "order/order/task/queryRunningTasksByCell"
SIM = "dispatcher/process/isSimulation"
DEVICE = "equipment/equipment/get"
SITES = "canvas/resourcePosition/selectList"
MATERIALS = "materiel/craftMateriel/selectLocationMateriel"
QUERY = "materiel/craftMateriel/query"
UPDATE = "materiel/craftMateriel/update"
ORDERS = "order/order/find/page"
ORDER = "order/order/get"
ORDER_TASKS = "order/order/task/find/page"
TASK = "order/order/task/get"
ADD = "order/order/add"
EXAMINE = "order/order/examine"
DEPLOY = "order/order/task/deployOrder"
START = "order/order/task/start"
START_ORDER = "order/order/start"
LOG = "dispatcher/process/getTaskRunLog"
SKIP = "dispatcher/process/skip"
READS = {CELL, OVERVIEW, RUNNING, SIM, DEVICE, SITES, MATERIALS, QUERY, ORDERS, ORDER,
         ORDER_TASKS, TASK, LOG}
WRITES = {UPDATE, ADD, EXAMINE, DEPLOY, START, START_ORDER, SKIP}
SNAPSHOT_KEYS = ("craftVersion", "id", "name", "nodeData", "res1", "version")
ROOT = Path(__file__).resolve().parents[2]


class BridgeError(RuntimeError):
    """Stop the operation. In particular, a transport failure is not a rejection."""


class UnsupportedRoute(BridgeError):
    """Only an explicit missing route may enable the alternative start endpoint."""


def require(ok, message):
    if not ok:
        raise BridgeError(message)


def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, "ambiguous JSON with duplicate keys")
        obj[key] = value
    return obj


def load_json(data):
    try:
        return json.loads(data, object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError) as exc:
        raise BridgeError("invalid JSON") from exc


def _positive(value, label):
    require(type(value) in (int, float) and math.isfinite(value) and value > 0,
            f"{label} must be a positive number")
    return value


def _base_url(url):
    require(isinstance(url, str) and not re.search(r"[\s\\%?#]", url),
            "invalid bridge_url")
    parts = parse.urlsplit(url)
    host = parts.hostname
    require(parts.scheme == "http" and host and parts.username is None
            and parts.path.rstrip("/") == "/exp" and parts.port != 0,
            "expected loopback HTTP /exp/ URL")
    # Pin localhost to a numeric address so name resolution cannot change the destination.
    try:
        ip = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
    except ValueError as exc:
        raise BridgeError("bridge_url must use loopback") from exc
    require(ip.is_loopback, "bridge_url must use loopback")
    literal = f"[{ip}]" if ip.version == 6 else str(ip)
    return f"http://{literal}:{parts.port or 80}/exp/"


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise BridgeError("bridge redirect refused")


class HttpBridge:
    def __init__(self, base, timeout=15):
        self.base = _base_url(base)
        self.timeout = _positive(timeout, "http_timeout_s")
        self.opener = request.build_opener(request.ProxyHandler({}), _NoRedirect())

    def post(self, path, body, *, write=False):
        require(path in (WRITES if write is True else READS | {SELECT}), "route not allowed")
        payload = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        req = request.Request(self.base + path, data=payload, method="POST",
                              headers={"Content-Type": "application/json; charset=utf-8"})
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                raw = response.read(16 * 1024 * 1024 + 1)
        except error.HTTPError as exc:
            exc.close()
            cls = UnsupportedRoute if exc.code in (404, 405, 501) else BridgeError
            raise cls(f"{path} HTTP {exc.code}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise BridgeError(f"{path} transport failure. Check current state before retrying") from exc
        require(len(raw) <= 16 * 1024 * 1024, "response too large")
        env = load_json(raw)
        require(isinstance(env, dict), f"{path} invalid envelope")
        if env.get("success") is not True or env.get("code") != "message.common.success":
            raise BridgeError(f"{path} controller refused request or returned unknown status")
        require(env.get("data") is not False or path == SIM, f"{path} returned false")
        return env.get("data")


def _field(obj, key):
    value = obj.get(key) if isinstance(obj, dict) else None
    require(type(value) in (int, str) and str(value).strip() and str(value) == str(value).strip()
            and not str(value).upper().startswith("YOUR_") and str(value).strip("0-"),
            f"missing or placeholder {key}")
    return value


def _same(left, right):
    return type(left) in (str, int) and type(right) in (str, int) and str(left) == str(right)


def _rows(data):
    if isinstance(data, dict):
        for key in ("records", "rows", "list", "items", "content", "data"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    require(isinstance(data, list) and all(isinstance(row, dict) for row in data),
            "expected a list of records")
    return data


def _only(rows, what):
    require(len(rows) == 1, f"expected exactly one {what}, got {len(rows)}")
    return rows[0]


def _unwrap(data, key):
    if isinstance(data, dict) and key in data:
        data = data[key]
    if isinstance(data, list):
        data = _only(data, key)
    require(isinstance(data, dict), f"invalid {key} detail")
    return data


def _log_rows(log):
    """Collect component records from flat and grouped run logs."""
    if isinstance(log, list):
        for item in log:
            yield from _log_rows(item)
    elif isinstance(log, dict):
        if "componentStatus" in log:
            yield log
        for value in log.values():
            if isinstance(value, (dict, list)):
                yield from _log_rows(value)


# Match the whole diagnostic. A known token embedded in an unrelated failure is insufficient.
PARSE_MARKER = re.compile(
    r"输入字符串的格式不正确|(?<![A-Za-z0-9_])"
    r"(?:(?i:(?:System\.)?FormatException|Input string was not in a correct format)|OVER)"
    r"(?![A-Za-z0-9_])")
PARSE_CONTEXT = re.compile(
    r"酶标仪|读板仪?|驱动|读取|执行|纯?解析|数值|数据|读数|结果|失败|异常|错误|饱和|抛出|发生|时"
    r"|plate|reader|driver|reading|read|OD|data|result|value|parse|parsing|error|failed|failure"
    r"|(?:the )?input string|was not in a correct format"
    r"""|[\s:：,，.。;；/()（）\[\]'"\-]""", re.I)
MOTION_FAULT = re.compile(
    r"机械|硬件|运动|移动|移板|搬板|搬运|电机|夹爪|碰撞|卡板|托盘|超时|限位|急停|复位|传感器"
    r"|robot|motion|mechanic|hardware|grip|motor|collision|jam|tray|timeout|move|axis|sensor|\barm\b", re.I)


def _known_reader_error(step):
    info = step.get("stepInfo")
    if not isinstance(info, str) or not PARSE_MARKER.search(info):
        return False
    if PARSE_CONTEXT.sub("", PARSE_MARKER.sub("", info)):
        return False
    # A component name or a second diagnostic can identify a motion fault even when
    # stepInfo only contains the driver's exception type.
    for key, value in step.items():
        if key.lower().endswith("id"):
            continue
        if MOTION_FAULT.search(str(value)):
            return False
        if key in ("errorMessage", "errorInfo", "errorMsg", "exception", "fault") and value and value != info:
            return False
    return True


def snapshot_hash(snapshot):
    if isinstance(snapshot, str):
        snapshot = load_json(snapshot)
    require(isinstance(snapshot, dict) and all(k in snapshot for k in SNAPSHOT_KEYS),
            "incomplete craftSnapshot")
    fields = {k: snapshot[k] for k in SNAPSHOT_KEYS}
    for key in ("nodeData", "res1"):
        if isinstance(fields[key], str):
            try:
                fields[key] = load_json(fields[key])
            except BridgeError as exc:
                if not isinstance(exc.__cause__, ValueError):
                    raise
                # Some versions store plain text here.
    raw = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _save(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")
    temp.replace(path)


def _utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class _Journal:
    """One fresh directory per execution. A pending send survives an interrupted POST."""
    def __init__(self, command, out_dir):
        self.out = None
        self.report = {"command": command, "ok": False, "dry_run": out_dir is None,
                       "writes": [], "started_at": _utc()}
        if out_dir is not None:
            self.out = Path(out_dir)
            self.out.mkdir(parents=True, exist_ok=False)
            self.report["directory"] = str(self.out)
            self.record("preflight")

    def record(self, stage):
        self.report.update(stage=stage, updated_at=_utc())
        if self.out:
            _save(self.out / "cycle-ledger.json", self.report)

    def finish(self, ok):
        self.report["ok"] = ok
        self.record("complete" if ok else "stopped")
        if self.out:
            _save(self.out / "report.json", self.report)
        return self.report


class SynpanClient:
    """One command per call. The only session mutation in a preview is SELECT."""
    def __init__(self, site, bridge=None):
        require(isinstance(site, dict), "site must be a JSON object")
        self.site = site
        self.cell = _field(site, "workcell_id")
        self.fluent = _field(site, "fluent_equipment_id")
        self.reader = _field(site, "reader_equipment_id")
        require(not _same(self.fluent, self.reader), "equipment IDs must differ")
        self.material = site.get("material")
        self.mid = _field(self.material, "id")
        self.name = _field(self.material, "name")
        self.slots = site.get("handoff_sites")
        require(isinstance(self.slots, dict), "missing handoff_sites")
        ids = [_field(self.slots.get(k), "position_id") for k in ("3-1", "4-1")]
        require(not _same(*ids), "handoff positions must differ")
        self.interval = _positive(site.get("poll_interval_s", 0.5), "poll_interval_s")
        self.timeout = _positive(site.get("task_timeout_s", 900), "task_timeout_s")
        self.xml_timeout = _positive(site.get("xml_timeout_s", 45), "xml_timeout_s")
        self.bridge = bridge or HttpBridge(site.get("bridge_url"), site.get("http_timeout_s", 15))

    def _cell_check(self):
        cell = self.bridge.post(CELL, {})
        require(isinstance(cell, dict) and _same(cell.get("workCellId"), self.cell),
                "active workcell mismatch")

    def _scope(self, row):
        for key in ("workCellId", "islandId"):
            if key in row:
                require(_same(row[key], self.cell), f"{key} mismatch")

    def _send(self, path, body):
        require(self.journal.out is not None and path in WRITES, "write in preview refused")
        require(self.bridge.post(SIM, {"workCellId": self.cell}) is False,
                "simulation flag changed before write")
        self._cell_check()
        entry = {"path": path, "at": _utc(), "state": "sending"}
        self.report["writes"].append(entry)
        self.journal.record("sending")
        try:
            result = self.bridge.post(path, body, write=True)
        except UnsupportedRoute:
            entry["state"] = "unsupported"
            raise
        entry["state"] = "acknowledged"
        self.journal.record("acknowledged")
        return result

    def _device(self, device_id):
        device = _unwrap(self.bridge.post(DEVICE, {"equipmentId": device_id}), "equipment")
        self._scope(device)
        require(_same(device.get("equipmentId"), device_id), "equipment identity mismatch")
        return device.get("equipmentStatus")

    def _material_match(self, records):
        matching = [m for m in records if m.get("materielName") == self.name
                    or _same(m.get("materielId", m.get("id")), self.mid)]
        if len(matching) != 1:
            return None
        row = matching[0]
        self._scope(row)
        if row.get("materielName") == self.name and _same(row.get("materielId", row.get("id")), self.mid):
            return row
        return None

    def _status(self):
        self._cell_check()
        post = self.bridge.post
        body = {"workCellId": self.cell}
        simulation = post(SIM, body)
        overview = _unwrap(post(OVERVIEW, body), "overview")
        self._scope(overview)
        tasks = _rows(post(RUNNING, body))
        for t in tasks:
            self._scope(t)
        devices = {"fluent": self._device(self.fluent), "reader": self._device(self.reader)}
        positions = _rows(post(SITES, {}))
        materials = _rows(post(MATERIALS, body))
        self._cell_check()
        material = self._material_match(materials)
        for p in positions:
            self._scope(p)
            require("occupationTaskId" in p, "unknown position reservation")
        reservations = [p["occupationTaskId"] for p in positions if p["occupationTaskId"] not in (None, "")]
        require(all(type(i) in (str, int) for i in reservations), "invalid position reservation")
        occ = {}
        for key in ("3-1", "4-1"):
            slot = _only([p for p in positions if _same(p.get("equipmentId"), self.fluent)
                          and p.get("coordinate") == key], f"Fluent position {key}")
            require(_same(slot.get("positionId"), self.slots[key]["position_id"])
                    and "positionOccupancyStatus" in slot, f"unverified position {key}")
            occ[key] = slot["positionOccupancyStatus"]
        held = [k for k, v in occ.items() if _same(v, self.mid)]
        total_held = sum(_same(p.get("positionOccupancyStatus"), self.mid) for p in positions)
        task_count = overview.get("runningTaskNum")
        device_count = overview.get("runningEquipmentNum")
        blockers = []
        if simulation is not False:
            blockers.append("simulation flag must be false")
        if not _same(task_count, 0) or not _same(device_count, 0) or tasks or reservations:
            blockers.append("workcell busy, reserved or counts unknown")
        for name, state in devices.items():
            if state != "free":
                blockers.append(f"{name} is not free")
        if material is None:
            blockers.append("material registration missing, mismatched or ambiguous")
        if any(v is not None and not _same(v, self.mid) for v in occ.values()):
            blockers.append("handoff position occupied by another material or unknown")
        if total_held > 1 or total_held != len(held):
            blockers.append("material duplicated or registered outside handoff")
        return {
            "workCellId": self.cell, "simulation": simulation, "devices": devices,
            "runningTaskNum": task_count, "runningEquipmentNum": device_count,
            "running_task_ids": [t.get("taskId", t.get("id")) for t in tasks],
            "reserved": len(reservations), "reservation_task_ids": list(dict.fromkeys(reservations)),
            "occupancy": occ,
            "registered_site": held[0] if len(held) == 1 else None,
            "material_registered": material is not None,
            "display_location": material.get("location") if material else None,
            "blockers": blockers,
        }

    def _ready(self, state, target=None):
        require(not state["blockers"], " / ".join(state["blockers"]))
        if target:
            require(state["registered_site"] == target, f"verify physical plate and sync to {target}")

    def _sync(self, state, target, report):
        self._ready(state)
        require(target in ("3-1", "4-1"), "invalid handoff target")
        report.update(target=target, change_needed=state["registered_site"] != target)
        if not report["change_needed"]:
            return
        info = self.slots[target]
        data = self.bridge.post(QUERY, {"id": self.mid, "workCellId": self.cell,
                                        "materielName": self.name})
        rows = [data] if isinstance(data, dict) and "materielName" in data else _rows(data)
        record = self._material_match(rows)
        require(record and _same(record.get("id", self.mid), self.mid), "material query mismatch")
        location_id = info["position_id"]
        if type(record.get("locationId")) is int:
            require(str(location_id).isdecimal(), "expected numeric locationId")
            location_id = int(location_id)
        elif isinstance(record.get("locationId"), str):
            location_id = str(location_id)
        patch = dict(record, workCellId=self.cell, id=self.mid, locationId=location_id,
                     location=_field(info, "location"),
                     locationAnotherName=_field(info, "location_another_name"))
        if "positionId" in patch:
            patch["positionId"] = info["position_id"]
        if self.journal.out:
            latest = self._status()
            self._ready(latest)
            require(latest["occupancy"] == state["occupancy"], "occupancy changed before sync")
            self._send(UPDATE, patch)
            after = report["after"] = self._status()
            self._ready(after, target)  # Display strings can lag behind resourcePosition.

    def _order(self, oid):
        order = _unwrap(self.bridge.post(ORDER, {"id": oid}), "order")
        self._scope(order)
        require(_same(order.get("id"), oid), "order identity mismatch")
        digest = snapshot_hash(order.get("craftSnapshot"))
        self.report["snapshot_sha256"] = digest
        require(digest == str(self.site.get("frozen_craft_sha256")).lower(),
                "craftSnapshot differs from the reviewed six-key hash")
        return order

    def _reference(self):
        number = _field(self.site, "reference_order_no")
        page = self.bridge.post(ORDERS, {"orderNo": number, "pageNumber": 1, "pageSize": 20})
        hit = _only([r for r in _rows(page) if _same(r.get("orderNo"), number)], "reference order")
        self._scope(hit)
        ref = self._order(_field(hit, "id"))
        require(_same(ref.get("orderNo"), number), "reference order number mismatch")
        return ref

    def _draft(self, ref):
        name = "Bridge_" + uuid.uuid4().hex[:16]
        kind = _field(self.material, "kind")
        task = {
            "taskName": name + "_01", "description": "", "priorityLevel": 2,
            "inputs": [
                {"inputName": "M", "inputType": "material", "inputTypeName": "物料",
                 "inputKind": kind, "inputObjId": self.mid, "inputObjName": self.name,
                 "inputRest": "1", "inputStatus": 3}
            ],
            "outputs": [
                {"outputName": "M", "outputType": "material", "outputTypeName": "物料",
                 "outputKind": kind, "outputDefineName": self.name, "outputObjId": self.mid,
                 "outputRest": "1", "outputStatus": 1},
                {"outputName": "OD", "outputType": "data", "outputTypeName": "数据",
                 "outputKind": "generalDataMatrix", "outputDefineName": "OD",
                 "outputRest": None, "outputStatus": 1}
            ],
        }
        # Rebuild from an allowlist. Never resubmit a historical order/task object.
        return {"orderName": name, "islandId": self.cell, "orderStatus": 2, "remark": "",
                "craftId": _field(ref, "craftId"), "craftName": _field(ref, "craftName"),
                "craftNo": _field(ref, "craftNo"), "craftSnapshot": ref["craftSnapshot"],
                "tasks": [task]}

    @staticmethod
    def _tasks(order):
        for key in ("tasks", "taskList", "orderTasks"):
            if order.get(key) is not None:
                return _rows(order[key])
        return []

    def _new_order(self, oid, ref, draft):
        order = self._order(oid)
        require(not _same(_field(order, "orderNo"), ref["orderNo"])
                and order.get("orderName") == draft["orderName"]
                and _same(order.get("craftId"), draft["craftId"]),
                "new order identity mismatch")
        return order

    def _new_task(self, order, ref):
        rows = self._tasks(order)
        if not rows:
            page = self.bridge.post(ORDER_TASKS, {"orderId": order["id"], "pageNumber": 1,
                                                   "pageSize": 2})
            rows = _rows(page)
        task = _only(rows, "new task")
        self._scope(task)
        old_ids = ref.get("taskIds") or []
        if isinstance(old_ids, str):
            old_ids = old_ids.split(",")
        require(isinstance(old_ids, list), "invalid reference task IDs")
        old = {str(i).strip() for i in old_ids}
        old.update(str(t.get("id")) for t in self._tasks(ref))
        tid = _field(task, "id")
        require(str(tid) not in old, "refusing historical task")
        require(_same(task.get("orderId", order["id"]), order["id"])
                and task.get("taskName") == self.report["taskName"], "new task identity mismatch")
        require(_same(self.report.get("taskId", tid), tid), "new task changed after deployment")
        self.report["taskId"] = tid
        return task

    def _task(self):
        tid = self.report["taskId"]
        task = _unwrap(self.bridge.post(TASK, {"id": tid}), "task")
        self._scope(task)
        require(_same(task.get("id", task.get("taskId")), tid), "wrong task returned")
        if "orderId" in self.report:
            require(_same(task.get("orderId"), self.report["orderId"])
                    and task.get("taskName") == self.report["taskName"], "polled task changed")
        require("taskStatus" in task, "missing task status")
        return task

    def _start(self):
        try:
            self._send(START, {"id": self.report["taskId"]})
        except UnsupportedRoute:
            require(self.report["writes"][-1]["path"] == START
                    and self.report["writes"][-1]["state"] == "unsupported",
                    "start request not sent")
            # Neither a timeout nor a generic business failure proves the task didn't start.
            require(_same(self._task()["taskStatus"], 2), "task no longer waiting for start")
            self._send(START_ORDER, {"id": self.report["orderId"]})

    def _pause(self, deadline, message):
        left = deadline - time.monotonic()
        require(left > 0, message)
        time.sleep(min(left, self.interval))

    def _wait_for_return(self):
        deadline = time.monotonic() + self.timeout
        transitions = self.report["task_statuses"] = []
        while True:
            status = self._task()["taskStatus"]
            if not transitions or status != transitions[-1]:
                transitions.append(status)
                self.journal.record("polling")
            if _same(status, 8):
                break
            require(str(status) in ("2", "3", "6"), "failed or unknown task status. Inspect run log")
            self._pause(deadline, "task timeout. Inspect ledger and equipment before acting")
        while True:
            state = self.report["after"] = self._status()
            require(state["simulation"] is False, "simulation flag changed")
            if not state["blockers"] and state["registered_site"] == "4-1":
                self.journal.record("returned")
                return
            self._pause(deadline, "task finished but plate return, reservations or devices unconfirmed")

    def _measurement(self, docs, since_ns):
        deadline = time.monotonic() + self.xml_timeout
        while True:
            newest = []
            latest_time = since_ns - 1
            for path in docs.rglob("*"):
                if path.suffix.lower() != ".xml":
                    continue
                meta = path.lstat()
                if not stat.S_ISREG(meta.st_mode):
                    continue
                stamp = meta.st_mtime_ns
                if stamp > latest_time:
                    latest_time, newest = stamp, [path]
                elif stamp == latest_time and stamp >= since_ns:
                    newest.append(path)
            if newest:
                path = _only(newest, "newest measurement XML")
                require(latest_time <= time.time_ns(), "future XML timestamp. Check host clock")
                data = xml_reader.read_bytes(path)
                require(path.stat().st_mtime_ns == latest_time, "XML changed while reading")
                out = self.journal.out
                raw_path = out / "measurement.xml"
                raw_path.write_bytes(data)
                os.utime(raw_path, ns=(latest_time, latest_time))
                self.report["xml_mtime_ns"] = latest_time
                self.report["xml_sha256"] = hashlib.sha256(data).hexdigest()
                plate = xml_reader.read_plate(data, self.report["taskName"],
                                              self.site.get("wavelength_nm", 600),
                                              self.site["known_empty_sha256"])
                (out / "measurement.csv").write_bytes(plate.csv_bytes())
                self.report["measurement"] = plate.summary()
                return
            self._pause(deadline, "no fresh XML since deployment. Refusing older files")

    def _run(self, state, auto_sync):
        needs_sync = (auto_sync and state["registered_site"] == "4-1"
                      and state["occupancy"]["3-1"] is None)
        self._ready(state, "4-1" if needs_sync else "3-1")
        xml_reader.digest_list(self.site.get("known_empty_sha256"))
        wave = self.site.get("wavelength_nm", 600)
        require(type(wave) is int and wave > 0, "invalid wavelength_nm")
        directory = _field(self.site, "documents_dir")
        require(isinstance(directory, str), "documents_dir must be a local path")
        docs = Path(directory).resolve()
        require(docs.is_dir(), "reader documents_dir does not exist")
        if self.journal.out:
            require(not self.journal.out.resolve().is_relative_to(docs),
                    "keep execution evidence outside the reader XML directory")
        ref = self._reference()
        draft = self._draft(ref)
        self.report.update(orderName=draft["orderName"], taskName=draft["tasks"][0]["taskName"],
                           planned_steps=[ADD, EXAMINE, DEPLOY, START])
        if needs_sync:
            # Validate the frozen craft and XML settings before the first registration write.
            # Keep the immediate readback separate from the final plate return in "after".
            self.report["planned_steps"].insert(0, "sync_material")
            sync = self.report["sync_material"] = {"from": "4-1"}
            self._sync(state, "3-1", sync)
            if self.journal.out:
                self.journal.record("material_synced")
        if not self.journal.out:
            return
        self._ready(self._status(), "3-1")
        reply = self._send(ADD, draft)
        if isinstance(reply, dict):
            reply = reply.get("id", reply.get("orderId"))
        oid = _field({"id": reply}, "id")
        require(not _same(oid, ref["id"]), "refusing historical order")
        self.report["orderId"] = oid
        self.journal.record("created")
        order = self._new_order(oid, ref, draft)
        self.report["orderNo"] = order["orderNo"]
        require(_same(order.get("orderStatus"), 2), "unexpected submitted order status")
        tasks = self._tasks(order)
        if tasks:
            self._new_task(order, ref)
        self._send(EXAMINE, {"id": oid, "orderStatus": 3})
        self._ready(self._status(), "3-1")
        since_ns = self.report["deployed_after_ns"] = time.time_ns()
        self._send(DEPLOY, {"id": oid})
        order = self._new_order(oid, ref, draft)
        task = self._new_task(order, ref)
        self.journal.record("deployed")
        if _same(task.get("taskStatus"), 2):
            self._start()
        else:
            require(_same(task.get("taskStatus"), 3), "unexpected post-deploy task status")
            self.report["started_on_deploy"] = True
        self._wait_for_return()
        self._measurement(docs, since_ns)

    def _error_step(self, state, auto_known_parse_error):
        tid = self.report["taskId"]
        require(state["simulation"] is False and _same(state["runningTaskNum"], 1)
                and _same(_only(state["running_task_ids"], "running task"), tid),
                "need exactly the selected running task in real mode")
        require(state["devices"] == {"fluent": "free", "reader": "working"}
                and _same(state["runningEquipmentNum"], 1), "reader must be the sole working device")
        require(all(v is None for v in state["occupancy"].values()), "handoff must be clear")
        require(all(_same(i, tid) for i in state["reservation_task_ids"]), "foreign reservation")
        require(str(self._task()["taskStatus"]) in ("3", "6"), "task not in an active state")
        logs = self.bridge.post(LOG, {"taskId": tid})
        errors = [r for r in _log_rows(logs) if re.search(
            r"错误|失败|故障|\b(?:error|failed|failure)\b", str(r["componentStatus"]), re.I)]
        step = _only(errors, "failed step")
        require(step["componentStatus"] == "执行错误", "unrecognized failure status")
        self._scope(step)
        require(_same(step.get("taskId", tid), tid)
                and _same(step.get("equipmentId", self.reader), self.reader),
                "failed step does not belong to selected reader task")
        if auto_known_parse_error:
            require(_same(step.get("equipmentId"), self.reader) and _known_reader_error(step),
                    "not a confirmed reader-only parse error. L3 human review required")
        return _field(step, "stepId"), step.get("stepInfo") if auto_known_parse_error else None

    def _recover(self, state, task_id, step_id, auto_known_parse_error):
        self.report["taskId"] = _field({"task_id": task_id}, "task_id")
        step, info = self._error_step(state, auto_known_parse_error)
        self.report["stepId"] = step
        require(step_id is None or _same(step_id, step), "step changed since preview")
        if auto_known_parse_error:
            self.report.update(autonomy_level="L2_AUTO_ALLOW", recovery_reason="known_reader_parse_error",
                               parse_markers=list(dict.fromkeys(PARSE_MARKER.findall(info))))
        if self.journal.out:
            require(auto_known_parse_error or step_id is not None,
                    "manual recovery requires L3 approval and --step-id from the preview")
            latest, latest_info = self._error_step(self._status(), auto_known_parse_error)
            require(_same(latest, step) and latest_info == info, "failed step or diagnostic changed")
            self._send(SKIP, {"id": step})
            self._wait_for_return()

    def command(self, name, *, execute=False, target="3-1", task_id=None, step_id=None, out_dir=None,
                auto_sync=False, auto_known_parse_error=False):
        require(name in ("status", "sync-material", "run", "recover-skip"), "unknown command")
        require(type(execute) is bool and not (execute and name == "status"), "invalid execute flag")
        require(type(auto_sync) is bool and (not auto_sync or name == "run"), "invalid auto_sync flag")
        require(type(auto_known_parse_error) is bool and (not auto_known_parse_error or name == "recover-skip"),
                "invalid auto_known_parse_error flag")
        if execute and out_dir is None:
            out_dir = ROOT / "out" / "synpan" / (datetime.now().strftime("%Y%m%d-%H%M%S-")
                                                  + uuid.uuid4().hex[:8])
        self.journal = _Journal(name, out_dir if execute else None)
        self.report = self.journal.report
        if name == "recover-skip":
            self.report.update(autonomy_level="L3_HUMAN_REQUIRED", measurement_verified=False,
                               auto_known_parse_error=auto_known_parse_error)
        try:
            self.bridge.post(SELECT, {"currentCellId": self.cell})
            state = self._status()
            if name == "status":
                self.report.update(state)
                return self.journal.finish(not state["blockers"])
            self.report["before"] = state
            if name == "sync-material":
                self._sync(state, target, self.report)
            elif name == "run":
                self._run(state, auto_sync)
            else:
                self._recover(state, task_id, step_id, auto_known_parse_error)
            return self.journal.finish(True)
        except Exception as exc:
            self.report["error"] = str(exc)
            if name == "recover-skip":
                self.report["autonomy_level"] = "L3_HUMAN_REQUIRED"
            if isinstance(exc, xml_reader.MeasurementError):
                self.report.update(over_wells=exc.over_wells, measured=exc.measured)
            self.journal.finish(False)
            if not isinstance(exc, (BridgeError, ValueError, OSError)):
                raise
            return self.report
