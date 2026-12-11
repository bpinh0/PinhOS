# PinhDeck Parametric Concept Enclosure

> **Concept model only — not a manufacturing drawing.** Dimensions reflect the PinhDeck target specification and are subject to change.

## Files

- `pinhdeck_enclosure.scad` — Parametric OpenSCAD model using the PinhDeck target envelope (`160 x 92 x 20.4 mm`, origin at centre of body, front face at `+Z`).
- `out/` — Destination directory for rendered PNG previews and STL exports (generated locally with OpenSCAD).

## Render commands

Requires [OpenSCAD](https://openscad.org/) on your `PATH`.

```bash
mkdir -p hardware/out

# PNG previews of each part and the exploded assembly
openscad -o hardware/out/assembly.png --imgsize=1200,900 -D 'part="assembly"' -D 'explode=12' hardware/pinhdeck_enclosure.scad
openscad -o hardware/out/bezel.png --imgsize=1200,900 -D 'part="bezel"' hardware/pinhdeck_enclosure.scad
openscad -o hardware/out/shell.png --imgsize=1200,900 -D 'part="shell"' hardware/pinhdeck_enclosure.scad
openscad -o hardware/out/battery_door.png --imgsize=1200,900 -D 'part="battery_door"' hardware/pinhdeck_enclosure.scad
openscad -o hardware/out/bay_module.png --imgsize=1200,900 -D 'part="bay_module"' hardware/pinhdeck_enclosure.scad

# STL exports for shell and bezel
openscad -o hardware/out/shell.stl -D 'part="shell"' hardware/pinhdeck_enclosure.scad
openscad -o hardware/out/bezel.stl -D 'part="bezel"' hardware/pinhdeck_enclosure.scad
```
