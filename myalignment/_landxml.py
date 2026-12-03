"""Shared LandXML 1.2 document and unit handling."""
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET


_NS = "http://www.landxml.org/schema/LandXML-1.2"
_TAGS = {"": _NS}
_METRES = {
    (f"{{{_NS}}}Metric", "meter"): 1.0,
    (f"{{{_NS}}}Imperial", "foot"): 0.3048,
    (f"{{{_NS}}}Imperial", "USSurveyFoot"): 1200 / 3937,
}


def read_document(path: str | Path) -> tuple[ET.Element, float]:
    root = ET.parse(path).getroot()
    if root.tag != f"{{{_NS}}}LandXML" or root.get("version") != "1.2":
        raise ValueError("Expected a LandXML 1.2 document")

    units = root.findall("Units/*", _TAGS)
    if len(units) != 1:
        raise ValueError("Expected one LandXML unit system")
    factor = _METRES.get((units[0].tag, units[0].get("linearUnit")))
    if factor is None:
        raise ValueError("LandXML Units must specify meter, foot or USSurveyFoot")
    return root, factor


def new_document() -> ET.Element:
    now = datetime.now(timezone.utc)
    root = ET.Element("LandXML", xmlns=_NS, version="1.2", date=now.date().isoformat(),
                      time=now.timetz().isoformat(timespec="seconds"))
    units = ET.SubElement(root, "Units")
    ET.SubElement(units, "Metric", linearUnit="meter", areaUnit="squareMeter", volumeUnit="cubicMeter",
                  temperatureUnit="celsius", pressureUnit="milliBars", angularUnit="decimal degrees",
                  directionUnit="decimal degrees")
    return root


def write_document(root: ET.Element, path: str | Path) -> None:
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
