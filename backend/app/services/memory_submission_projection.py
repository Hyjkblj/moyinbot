"""Location-preserving, read-only observations from formal submissions."""
import json
from io import BytesIO
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from app.domain.memory_consistency import should_run_consistency
from app.domain.memory_fact_semantics import (
    business_context,
    business_identifier,
    business_qualifier,
    observed_attribute,
    student_attribute_key,
    workbook_context_labels,
)
from app.domain.sequence_contract import digest, encode
from app.repositories.memory_consistency import _form_values
from app.services.memory_document_parser import _check_package, _DocumentError, _sheet_entries
from app.services.memory_fill_artifacts import _verified_template
from app.services.object_storage import ObjectStorageError, get_object_storage

MAX_CELLS = 20_000
MAX_PAGE_BYTES = 24 * 1024


def _attach_business_entities(observations, scope_for):
    grouped = {}
    for item in observations:
        item["context"]["businessEntities"] = []
        scope = scope_for(item)
        if scope is not None:
            grouped.setdefault(scope, []).append(item)
    for items in grouped.values():
        entries = []
        for item in items:
            field = business_identifier(item["label"]) or business_qualifier(item["label"])
            value = item["value"]
            if (field and (type(value) is int or isinstance(value, str)) and str(value).strip()
                    and "part" not in item["locator"]):
                evidence_refs = [item["observationRef"]]
                header_ref = item["context"].get("headerRef")
                if header_ref:
                    evidence_refs.append(header_ref)
                entries.append({**field, "value": str(value), "evidenceRefs": evidence_refs})
        contexts = {}
        for item in items:
            attribute = observed_attribute(item["label"])
            if attribute not in contexts:
                entity_type, field = attribute
                contexts[attribute] = business_context(entries, entity_type, exclude=field)
            context = contexts[attribute]
            if context:
                item["context"]["businessEntities"] = [context]


def _observation(locator, label, value, source_hash, context=None):
    return {"observationRef": digest([source_hash, locator]), "locator": locator,
            "label": label, "value": value, "context": context or {}, "sourceHash": source_hash}


def workbook_observations(data, file_ref, checksum, registered_cells=(), *, context_version=0):
    """Enumerate actual cells, including cells beyond any prefill capacity."""
    names = _check_package(data, "xlsx")
    if any(name.lower().startswith("xl/externallinks/") for name in names):
        raise ValueError("External workbook links are unsupported")
    workbook = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
    observations = []
    labels = {(entry["sheet"], entry["cell"]): entry["label"] for entry in registered_cells}
    try:
        if len(workbook.sheetnames) != len(workbook.worksheets):
            raise ValueError("Workbook includes unreadable sheets")
        for sheet in workbook.worksheets:
            entries = {}
            for entry in _sheet_entries(sheet, None):
                if entry.get("valueType") in {"formula", "error"}:
                    raise ValueError("Workbook includes unverified cells")
                value = entry.get("displayValue", entry.get("value"))
                if value is None or (isinstance(value, str) and not value.strip()):
                    continue
                cell = entry["locator"]["cell"]
                entries.setdefault(cell, []).append((entry, value))
                if len(entries) + len(observations) > MAX_CELLS:
                    raise ValueError("Workbook exceeds review cell budget")
            by_position = {coordinate_to_tuple(cell): parts[0][1] for cell, parts in entries.items()}
            table_labels = workbook_context_labels(by_position) if context_version == 1 else {}
            header_cells = {position for _, position in table_labels.values()}
            for cell, parts in entries.items():
                row, column = coordinate_to_tuple(cell)
                side = by_position.get((row, column - 1))
                header = by_position.get((row - 1, column))
                table_label, header_position = table_labels.get((row, column), ("", None))
                label = labels.get((sheet.title, cell), "")
                if context_version == 1:
                    label = label or table_label
                for index, (entry, value) in enumerate(parts):
                    if context_version == 1 and business_identifier(label) and type(value) is int:
                        value = str(value)
                    locator = {**entry["locator"], "fileId": file_ref}
                    if len(parts) != 1:
                        locator["part"] = index
                    context = {"sheet": sheet.title, "left": side if isinstance(side, str) else None,
                               "above": header if isinstance(header, str) else None}
                    if header_position:
                        header_address = f"{get_column_letter(header_position[1])}{header_position[0]}"
                        header_locator = {**entries[header_address][0][0]["locator"], "fileId": file_ref}
                        context["headerRef"] = digest([checksum, header_locator])
                        locator["headerCell"] = header_address
                    if (row, column) in header_cells and (sheet.title, cell) not in labels:
                        context["tableHeader"] = True
                    observation = _observation(
                        {key: item for key, item in locator.items() if key != "headerCell"},
                        label, value, checksum, context,
                    )
                    observation["locator"] = locator
                    observations.append(observation)
            if context_version == 1:
                sheet_observations = [item for item in observations if item["locator"]["sheet"] == sheet.title]
                entity_rows = {position[0] for position in table_labels}
                for (registered_sheet, registered_cell), registered_label in labels.items():
                    if registered_sheet == sheet.title and (
                        business_identifier(registered_label) or observed_attribute(registered_label)[0]
                    ):
                        entity_rows.add(coordinate_to_tuple(registered_cell)[0])
                _attach_business_entities(
                    sheet_observations,
                    lambda item, rows=entity_rows: (
                        row if (row := coordinate_to_tuple(item["locator"]["cell"])[0]) in rows else None
                    ),
                )
    finally:
        workbook.close()
    return observations


def project_submission(data, cursor=None, limit=32, *, context_version=0, projection_cache=None):
    if projection_cache and "page_data" in projection_cache:
        admission, observations = projection_cache["page_data"]
        return _observation_page(admission, observations, cursor, limit)
    node, files = data["node"], data["files"]
    adapter_version = data.get("policy", {}).get("documentAdapterVersion", 0)
    admission = should_run_consistency(node, files, adapter_version=adapter_version)
    fingerprint = data["fingerprint"]
    observations = []
    try:
        if adapter_version not in (0, 1):
            raise ValueError("Unknown document adapter version")
        if adapter_version == 1 and node["kind"] == "file" and (
            admission["excludedFormats"] or not admission["applicable"]
        ):
            raise ValueError("Submission contains unsupported files")
        if node["kind"] == "form":
            payload = json.loads(data["payload"])
            if not isinstance(payload, dict):
                raise ValueError("Invalid form snapshot")
            for field_id, label, value in _form_values(node, payload):
                if value is not None:
                    observation = _observation({"fieldId": field_id}, label, value, fingerprint,
                                               {"nodeTitle": node.get("title", "")})
                    attribute = student_attribute_key(label)
                    if context_version == 1 and attribute is not None:
                        observation["context"]["studentAttribute"] = attribute
                    observations.append(observation)
            if context_version == 1:
                _attach_business_entities(
                    observations, lambda _item: "form",
                )
        elif admission["applicable"]:
            storage = get_object_storage()
            admitted = set(admission["admittedFileIds"])
            for file in files:
                if file["id"] not in admitted:
                    continue
                checked = _verified_template(storage, file["storage_key"],
                                             {"sizeBytes": file["size_bytes"], "sha256": file["sha256"]})
                if adapter_version == 1 and not file["original_name"].lower().endswith(".xlsx"):
                    from app.services.memory_review_documents import document_observations
                    observations.extend(document_observations(
                        checked, file["original_name"], file["id"], file["sha256"],
                    ))
                    continue
                if adapter_version == 1:
                    # Include drawings, hidden sheets and other coverage checks.
                    from app.services.memory_review_documents import document_fragments
                    document_fragments(checked, file["original_name"])
                observations.extend(workbook_observations(checked, file["id"], file["sha256"],
                                                          data["policy"].get("cells", ()),
                                                          context_version=context_version))
        if context_version == 1:
            row = data.get("row", {})
            for item in observations:
                item["context"]["flowId"] = row.get("flow_id")
                item["context"]["flowVersionId"] = row.get("flow_version_id")
                item["context"]["flowTitle"] = row.get("flow_title")
                item["context"]["nodeTitle"] = node.get("title", "")
    except (ValueError, OSError, BadZipFile, InvalidFileException, _DocumentError, ObjectStorageError,
            KeyError, TypeError, OverflowError):
        return {**admission, "observations": [], "coverage": "partial", "nextCursor": None,
                "issues": ["submission_projection_unavailable"]}
    if projection_cache is not None:
        projection_cache["page_data"] = (admission, observations)
    return _observation_page(admission, observations, cursor, limit)


def _observation_page(admission, observations, cursor, limit):
    offset = 0 if cursor is None else cursor
    if type(offset) is not int or not 0 <= offset <= len(observations):
        raise ValueError("Invalid submission observation cursor")
    page, size = [], 0
    for item in observations[offset:offset + min(max(1, limit), 32)]:
        item_size = len(encode(item))
        if item_size > MAX_PAGE_BYTES and not page:
            return {**admission, "observations": [], "coverage": "partial", "nextCursor": None,
                    "issues": ["observation_too_large"]}
        if size + item_size > MAX_PAGE_BYTES:
            break
        page.append(item)
        size += item_size
    after = offset + len(page)
    return {**admission, "observations": page, "coverage": "complete",
            "nextCursor": after if after < len(observations) else None, "issues": []}
