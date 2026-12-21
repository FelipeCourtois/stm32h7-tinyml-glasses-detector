# Enclosure

Two-part case for the WeAct Studio MiniSTM32H7xx board with the OV2640 module,
designed in Autodesk Fusion and 3D-printed:

- `case/case_base.stl`: base.
- `case/case_lid.stl`: lid.

The case keeps the sensor at the same position and angle in every session, so
the capture geometry repeats between experiments; distances in the
experiments are measured from its front face. It mounts the sensor upside
down, which is why the firmware flips each frame vertically.
