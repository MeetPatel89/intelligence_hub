"""Rebuild the five CSVs from NCBI's pinned, compressed RCV release (Python 3.13+)."""

import argparse
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

RELEASE = "ClinVarRCVRelease_2026-10.xml.gz"
SOURCE = "https://ftp.ncbi.nlm.nih.gov/pub/clinvar/xml/RCV_release/" + RELEASE
MD5 = "e91106b1356a3b915ef2d1e3a47a0b96"
VARIATION_IDS = {7199, 35839, 48688, 92731, 92741, 120283}
FIELDS = {
    "variants": ("variation_id", "vcv_accession", "vcv_version", "gene", "preferred_name", "variant_type"),
    "conditions": ("condition_id", "preferred_name"),
    "interpretations": ("rcv_accession", "rcv_version", "variation_id", "classification", "review_status"),
    "interpretation_conditions": ("rcv_accession", "condition_id"),
    "submissions": ("scv_accession", "scv_version", "rcv_accession", "submitter", "classification", "review_status"),
}


def selected_records(stream):
    # The pinned release contains millions of large records. Frame the XML on record
    # boundaries, then parse just the candidates with an XML parser.
    end = b"</ClinVarSet>"
    ids = b"|".join(str(i).encode() for i in sorted(VARIATION_IDS))
    wanted = re.compile(rb'\sID="(?:' + ids + rb')"')
    carry = b""
    while chunk := stream.read(4 * 1024 * 1024):
        records = (carry + chunk).split(end)
        carry = records.pop()
        for record in records:
            start = record.find(b"<MeasureSet ")
            if start >= 0 and wanted.search(record, start, record.index(b">", start)):
                yield ET.fromstring(record[record.index(b"<ClinVarSet "):] + end)


def preferred(node):
    return node.findtext("Name/ElementValue[@Type='Preferred']")


def extract(stream):
    tables = {name: {} for name in FIELDS}

    def put(name, key, *row):
        if key in tables[name] and tables[name][key] != row:
            raise ValueError(f"Inconsistent {name} record for {key}")
        tables[name][key] = row

    for record in selected_records(stream):
        ref = record.find("ReferenceClinVarAssertion")
        measure = ref.find("MeasureSet")
        if measure is None or int(measure.attrib["ID"]) not in VARIATION_IDS:
            continue
        germline = ref.find("Classifications/GermlineClassification")
        if germline is None or ref.findtext("RecordStatus") != "current":
            continue
        vid = int(measure.attrib["ID"])
        allele = measure.find("Measure")
        gene = allele.findtext("MeasureRelationship[@Type='within single gene']/Symbol/ElementValue[@Type='Preferred']")
        if not gene:
            raise ValueError(f"Missing gene symbol for Variation ID {vid}")
        put("variants", vid, vid, measure.attrib["Acc"], int(measure.attrib["Version"]), gene,
            preferred(measure) or preferred(allele), allele.attrib["Type"])
        acc = ref.find("ClinVarAccession").attrib
        rcv = acc["Acc"]
        put("interpretations", rcv, rcv, int(acc["Version"]), vid, germline.findtext("Description"),
            germline.findtext("ReviewStatus"))
        for trait in ref.findall("TraitSet/Trait"):
            medgen = trait.find("XRef[@DB='MedGen']")
            cid = medgen.attrib["ID"] if medgen is not None else "ClinVarTrait:" + trait.attrib["ID"]
            put("conditions", cid, cid, preferred(trait))
            put("interpretation_conditions", (rcv, cid), rcv, cid)
        for scv in record.findall("ClinVarAssertion"):
            classification = scv.findtext("Classification/GermlineClassification")
            if classification is None:
                continue
            acc = scv.find("ClinVarAccession").attrib
            put("submissions", acc["Acc"], acc["Acc"], int(acc["Version"]), rcv,
                scv.find("ClinVarSubmissionID").get("submitter"), classification,
                scv.findtext("Classification/ReviewStatus"))
    if tables["variants"].keys() != VARIATION_IDS:
        raise ValueError("The archive did not contain every selected variation")
    return tables


def rebuild(archive, output):
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "md5").hexdigest() != MD5:
            raise ValueError(f"Expected NCBI checksum {MD5} for {RELEASE}")
    with gzip.open(archive, "rb") as f:
        tables = extract(f)
    output.mkdir(parents=True, exist_ok=True)
    manifest = {"publisher": "NCBI ClinVar", "release": "2026-10", "source_url": SOURCE,
                "source_md5": MD5, "variation_ids": sorted(VARIATION_IDS), "tables": {}}
    for name, rows in tables.items():
        path = output / (name + ".csv")
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(FIELDS[name])
            writer.writerows(rows[k] for k in sorted(rows))
        manifest["tables"][name] = {"rows": len(rows), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(", ".join(f"{len(rows)} {name}" for name, rows in tables.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help=SOURCE)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    rebuild(args.archive, args.output)
