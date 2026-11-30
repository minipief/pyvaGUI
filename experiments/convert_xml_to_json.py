"""Convert VA One XML materials to a pyvaGUI material library.

Run ``python convert_xml_to_json.py INPUT.xml [OUTPUT.json]``.
Only the Python standard library is needed. See --help for the assumptions.
"""

import argparse
import json
import math
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path


NAMESPACE = "http://www.esi-group.com/ns/VAOne"
AIR = {
    "c0": 343.0,
    "rho0": 1.23,
    "dynamic_viscosity": 1.84e-5,
    "kappa": 1.4,
    "Cp": 1005.1,
    "heat_conductivity": 0.0257673,
}


def number(element, attribute):
    """Read a finite numeric XML attribute."""
    try:
        value = float(element.attrib[attribute])
    except (KeyError, ValueError) as error:
        raise ValueError(f"invalid or missing attribute {attribute!r}") from error
    if not math.isfinite(value):
        raise ValueError(f"attribute {attribute!r} must be finite")
    return value


def positive(element, attribute):
    value = number(element, attribute)
    if value <= 0:
        raise ValueError(f"attribute {attribute!r} must be positive")
    return value


def identifier():
    return uuid.uuid4().hex


def porous_parameters(element):
    porosity = positive(element, "porosity")
    tortuosity = number(element, "tortuosity")
    if porosity > 1 or tortuosity < 1:
        raise ValueError("porosity must be <= 1 and tortuosity must be >= 1")
    return {
        "flow_res": positive(element, "flow_resistivity"),
        "porosity": porosity,
        "tortuosity": tortuosity,
        "length_visc": positive(element, "viscous_length"),
        "length_therm": positive(element, "thermal_length"),
    }


def loss_factor(element):
    value = number(element, "loss_factor")
    if value < 0:
        raise ValueError("loss_factor must be non-negative")
    return value


def convert_material(element, warnings):
    """Return one or more GUI records, or raise ValueError for invalid data."""
    kind = element.tag.rsplit("}", 1)[-1]
    name = element.findtext(f"{{{NAMESPACE}}}Name")
    if not name or not name.strip():
        raise ValueError("missing material name")
    name = name.strip()
    common = {"name": name, "id": identifier()}

    if kind == "Fluid":
        density = positive(element, "density")
        viscosity = positive(element, "kinematic_viscosity") * density
        prandtl = positive(element, "prandtl_number")
        warnings.append(
            f"{name}: Cp=1005.1 J/(kg K) and eta=0.01 assumed; "
            "thermal conductivity derived from Cp and Prandtl number."
        )
        return [{
            **common, "type": "fluid", "rho0": density,
            "c0": positive(element, "speed_of_sound"),
            "dynamic_viscosity": viscosity,
            "kappa": positive(element, "specific_heats_ratio"),
            "Cp": AIR["Cp"], "heat_conductivity": viscosity * AIR["Cp"] / prandtl,
            "eta": 0.01,
        }]

    if kind == "Isosolid":
        young = positive(element, "tensile_modulus")
        poisson = young / (2 * positive(element, "shear_modulus")) - 1
        if not 0 <= poisson < 0.5:
            raise ValueError("derived Poisson ratio must be in [0, 0.5)")
        warnings.append(f"{name}: eta=0.01 assumed (not present in XML).")
        return [{
            **common, "type": "isomat", "E": young,
            "rho0": positive(element, "density"), "nu": poisson, "eta": 0.01,
        }]

    if kind == "Fiber":
        flow_res = positive(element, "flow_resistivity")
        eta = loss_factor(element)
        parameters = ("porosity", "tortuosity", "viscous_length", "thermal_length")
        values = [number(element, parameter) for parameter in parameters]
        if all(value == 0 for value in values):
            warnings.append(
                f"{name}: missing porous parameters; using Delany-Bazley "
                "with default air properties (verify model choice)."
            )
            return [{
                **common, **AIR, "type": "delany_bazley", "eta": eta,
                "flow_res": flow_res, "miki": False,
            }]
        parameters = porous_parameters(element)
        warnings.append(
            f"{name}: using default air properties and a limp equivalent-fluid model."
        )
        return [{
            **common, **AIR, **parameters, "type": "equivalent_fluid",
            "rho_bulk": positive(element, "density"), "eta": eta, "limp": True,
        }]

    if kind == "Foam":
        parameters = porous_parameters(element)
        poisson = number(element, "poisson_ratio")
        if not 0 <= poisson < 0.5:
            raise ValueError("poisson_ratio must be in [0, 0.5)")
        frame_id = identifier()
        frame = {
            "name": f"{name} (frame)", "id": frame_id, "type": "isomat",
            "E": positive(element, "tensile_modulus"),
            "rho0": positive(element, "density"), "nu": poisson,
            "eta": loss_factor(element),
        }
        warnings.append(
            f"{name}: default air properties; XML density used as frame density; "
            "XML shear modulus not used (derived from E and Poisson ratio)."
        )
        return [frame, {
            **common, **AIR, **parameters, "type": "poroelastic",
            "solid_mat_id": frame_id, "limp": False,
        }]

    raise ValueError(f"unsupported material type {kind!r}")


def convert(input_path):
    root = ET.parse(input_path).getroot()
    if root.tag != f"{{{NAMESPACE}}}Model":
        raise ValueError("expected a VA One Model with the VA One namespace")
    section = root.find(f"{{{NAMESPACE}}}Materials")
    if section is None:
        raise ValueError("XML has no Materials section")

    materials = []
    warnings = []
    skipped = 0
    for element in section:
        try:
            materials.extend(convert_material(element, warnings))
        except ValueError as error:
            name = element.findtext(f"{{{NAMESPACE}}}Name") or "<unnamed>"
            warnings.append(f"Skipped {name}: {error}")
            skipped += 1
    if not materials:
        raise ValueError("no materials could be converted: " + "; ".join(warnings))
    return {"format_version": 1, "materials": materials}, warnings, skipped


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Porous materials use default air properties. Fluids use a default "
            "heat capacity; solids and fluids use a default loss factor. "
            "Foams are poroelastic with a separate frame; fibres with all four "
            "porous parameters zero are converted to Delany-Bazley. "
            "Review all warnings and material properties before calculation."
        ),
    )
    parser.add_argument("input", type=Path, help="VA One XML input")
    parser.add_argument(
        "output", type=Path, nargs="?", help="output JSON (default: INPUT.json)"
    )
    args = parser.parse_args()
    output = args.output or args.input.with_suffix(".json")
    try:
        data, warnings, skipped = convert(args.input)
        with output.open("x", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
    except (OSError, ET.ParseError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(
        f"Created {output}: {len(data['materials'])} records, "
        f"{skipped} source materials skipped."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())