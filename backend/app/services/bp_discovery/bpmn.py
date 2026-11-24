"""Выгрузка модели процесса, собранной по наблюдениям, в BPMN 2.0 с диаграммой."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from .schema import MODEL_STATUS

TASK_W, TASK_H = 150, 80
EVENT = 36
GATE = 50
MAIN_Y = 160
BRANCH_Y = 330
BRANCH_DY = 120
UNSURE = "основной путь (не уточнено)"


def _id(raw: str) -> str:
    return "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in raw) or "x"


def _evidence_doc(status: str, evidence: list[str]) -> str:
    text = f"Статус: {MODEL_STATUS.get(status, status)}"
    return text + (f"\nДоказательства: {', '.join(evidence)}" if evidence else "")


def export_bpmn(process: dict[str, Any], dest: Path) -> Path:
    model = (process.get("discovery") or {}).get("model") or {}
    steps = model.get("steps") or []
    if not steps:
        raise ValueError("Модель процесса ещё не собрана")
    gateways = {gw["after"]: gw for gw in model.get("gateways") or [] if gw.get("after")}
    step_ids = {step["id"] for step in steps}

    nodes: list[dict[str, Any]] = []
    flows: list[dict[str, Any]] = []

    def node(kind: str, node_id: str, name: str, x: int, y: int, doc: str = "") -> dict[str, Any]:
        w, h = {"task": (TASK_W, TASK_H), "gateway": (GATE, GATE)}.get(kind, (EVENT, EVENT))
        item = {"kind": kind, "id": node_id, "name": name, "x": x, "y": y - h // 2, "w": w, "h": h, "doc": doc}
        nodes.append(item)
        return item

    def flow(source: str, target: str, name: str = "", doc: str = "") -> None:
        flows.append({"id": f"Flow_{len(flows) + 1}", "source": source, "target": target, "name": name, "doc": doc})

    # Main chain: start → steps (each optionally followed by its gateway) → end.
    x = 80
    main = [node("start", "StartEvent_1", process.get("trigger") or "Начало", x, MAIN_Y)]
    gateway_of: dict[str, dict[str, Any]] = {}
    x += 110
    for step in steps:
        doc = "\n".join(
            part
            for part in (
                _evidence_doc(step["status"], step.get("evidence") or []),
                f"Действие: {step['action']}" if step.get("action") else "",
                f"Зачем: {step['reason']}" if step.get("reason") else "",
                f"Условия: {step['conditions']}" if step.get("conditions") else "",
                f"Вход: {step['inputs']}" if step.get("inputs") else "",
                f"Результат: {step['outputs']}" if step.get("outputs") else "",
                step.get("note", ""),
            )
            if part
        )
        name = step["title"] + (f" ({step['actor']})" if step.get("actor") else "")
        main.append(node("task", f"Task_{_id(step['id'])}", name, x, MAIN_Y, doc))
        x += TASK_W + 60
        gateway = gateways.get(step["id"])
        if gateway:
            who = f"Решает: {gateway['decision_maker']}" if gateway.get("decision_maker") else ""
            gate = node("gateway", f"Gateway_{_id(gateway['id'])}", gateway.get("question") or "Решение", x, MAIN_Y, who)
            main.append(gate)
            gateway_of[gate["id"]] = gateway
            x += GATE + 70
    main.append(node("end", "EndEvent_1", process.get("result") or "Конец", x, MAIN_Y))

    branch_row = 0
    for index in range(len(main) - 1):
        source, following = main[index], main[index + 1]
        if source["kind"] != "gateway":
            flow(source["id"], following["id"])
            continue
        gateway = gateway_of[source["id"]]
        to_next = [b for b in gateway["branches"] if b.get("to") and f"Task_{_id(b['to'])}" == following["id"]]
        if to_next:
            label = " / ".join(b["condition"] for b in to_next if b.get("condition"))
            flow(source["id"], following["id"], label, _evidence_doc(to_next[0]["status"], to_next[0].get("evidence") or []))
        else:
            flow(source["id"], following["id"], UNSURE)
        for branch in gateway["branches"]:
            if branch in to_next:
                continue
            doc = _evidence_doc(branch["status"], branch.get("evidence") or [])
            label = branch.get("condition") or ""
            if branch.get("to") in step_ids:
                flow(source["id"], f"Task_{_id(branch['to'])}", label, doc)
                continue
            y = BRANCH_Y + branch_row * BRANCH_DY
            branch_row += 1
            outcome = node(
                "task",
                f"Task_{_id(gateway['id'])}_{branch_row}",
                branch.get("outcome") or label or "Альтернативный маршрут",
                source["x"] + 40,
                y,
                doc,
            )
            flow(source["id"], outcome["id"], label, doc)
            end = node("end", f"End_{_id(gateway['id'])}_{branch_row}", "", outcome["x"] + TASK_W + 60, y)
            flow(outcome["id"], end["id"])

    by_id = {item["id"]: item for item in nodes}
    process_id = f"Process_{_id(process.get('code') or 'P')}"
    xml: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" '
        'xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" '
        'xmlns:di="http://www.omg.org/spec/DD/20100524/DI" '
        'id="Definitions_1" targetNamespace="http://bpmn.io/schema/bpmn">',
        f'  <bpmn:process id="{process_id}" name={quoteattr(process.get("name") or "")} isExecutable="false">',
    ]
    if model.get("summary"):
        xml.append(f"    <bpmn:documentation>{escape(model['summary'])}</bpmn:documentation>")
    tags = {"start": "startEvent", "end": "endEvent", "task": "userTask", "gateway": "exclusiveGateway"}
    for item in nodes:
        tag = tags[item["kind"]]
        xml.append(f'    <bpmn:{tag} id="{item["id"]}" name={quoteattr(item["name"])}>')
        if item["doc"]:
            xml.append(f"      <bpmn:documentation>{escape(item['doc'])}</bpmn:documentation>")
        xml.extend(f"      <bpmn:incoming>{f['id']}</bpmn:incoming>" for f in flows if f["target"] == item["id"])
        xml.extend(f"      <bpmn:outgoing>{f['id']}</bpmn:outgoing>" for f in flows if f["source"] == item["id"])
        xml.append(f"    </bpmn:{tag}>")
    for f in flows:
        head = f'    <bpmn:sequenceFlow id="{f["id"]}" sourceRef="{f["source"]}" targetRef="{f["target"]}"'
        if f.get("name"):
            head += f" name={quoteattr(f['name'])}"
        if f.get("doc"):
            xml.append(f"{head}><bpmn:documentation>{escape(f['doc'])}</bpmn:documentation></bpmn:sequenceFlow>")
        else:
            xml.append(f"{head} />")
    xml.append("  </bpmn:process>")
    xml.append('  <bpmndi:BPMNDiagram id="Diagram_1">')
    xml.append(f'    <bpmndi:BPMNPlane id="Plane_1" bpmnElement="{process_id}">')
    for item in nodes:
        marker = ' isMarkerVisible="true"' if item["kind"] == "gateway" else ""
        xml.append(f'      <bpmndi:BPMNShape id="{item["id"]}_di" bpmnElement="{item["id"]}"{marker}>')
        xml.append(f'        <dc:Bounds x="{item["x"]}" y="{item["y"]}" width="{item["w"]}" height="{item["h"]}" />')
        xml.append("      </bpmndi:BPMNShape>")
    bottom = max(item["y"] + item["h"] for item in nodes) + 50
    for f in flows:
        source, target = by_id[f["source"]], by_id[f["target"]]
        sx, sy = source["x"] + source["w"], source["y"] + source["h"] // 2
        tx, ty = target["x"], target["y"] + target["h"] // 2
        if tx >= sx and sy == ty:
            points = [(sx, sy), (tx, ty)]
        elif tx >= source["x"] and ty > sy:
            mid = source["x"] + source["w"] // 2
            points = [(mid, source["y"] + source["h"]), (mid, ty), (tx, ty)]
        else:
            sxm, txm = source["x"] + source["w"] // 2, target["x"] + target["w"] // 2
            points = [(sxm, source["y"] + source["h"]), (sxm, bottom), (txm, bottom), (txm, target["y"] + target["h"])]
        xml.append(f'      <bpmndi:BPMNEdge id="{f["id"]}_di" bpmnElement="{f["id"]}">')
        xml.extend(f'        <di:waypoint x="{px}" y="{py}" />' for px, py in points)
        xml.append("      </bpmndi:BPMNEdge>")
    xml.append("    </bpmndi:BPMNPlane>")
    xml.append("  </bpmndi:BPMNDiagram>")
    xml.append("</bpmn:definitions>")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(xml) + "\n", encoding="utf-8")
    return dest
