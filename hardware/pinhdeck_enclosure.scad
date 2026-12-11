// PinhDeck Concept Enclosure — Parametric OpenSCAD Model
// Concept model only — NOT a manufacturing drawing.
// Axes: X = width (92 mm), Y = length (160 mm), Z = thickness (20.4 mm)
// Origin at centre of body (0, 0, 0); front face at +Z (+body_h/2).

/* [Part Selection] */
part = "assembly"; // [assembly, bezel, shell, battery_door, bay_module]
explode = 0;       // [0:1:40]

/* [Body Envelope (mm)] */
body_l = 160.0;
body_w = 92.0;
body_h = 20.4;
wall_t = 2.0;
corner_r = 8.0;
edge_r = 2.0;
bezel_t = 3.4;
shell_draft_deg = 1.5;
bezel_draft_deg = 0.5;

/* [Display & Keyboard Windows (mm)] */
disp_win = 74.0;
disp_center_y = 35.0;
kb_w = 80.0;
kb_h = 58.0;
kb_center_y = -41.0;

/* [Rear Expansion Bay (mm)] */
bay_w = 62.0;
bay_l = 72.0;
bay_depth = 10.2;
bay_center_y = 34.0;
pogo_pins = 20;
pogo_pitch = 2.54;
magnet_d = 6.0;
magnet_h = 2.0;

/* [Battery Door (mm)] */
batt_door_w = 66.0;
batt_door_l = 66.0;
batt_door_t = 2.6;
batt_center_y = -40.0;
coin_slot_l = 10.0;
coin_slot_w = 2.0;

/* [Port Cutouts (mm)] */
usbc_w = 9.2;
usbc_h = 3.4;
jst_sh_w = 7.0;
jst_sh_h = 3.6;
hdr_2x10_w = 28.0;
hdr_2x10_h = 8.8;
trrs_d = 6.2;
mic_d = 1.6;
sd_slot_l = 13.0;
sd_slot_h = 2.2;
cutoff_sw_l = 9.0;
cutoff_sw_h = 3.5;
pinhole_d = 1.4;
spk_slot_w = 18.0;
spk_slot_h = 2.2;

/* [M2.5 Heat-Set Bosses (mm)] */
boss_od = 5.6;
boss_id = 3.6;
boss_depth = 5.5;

$fn = 48;

// Rounded 2D rectangle centred at origin
module rrect(w, l, r) {
    offset(r = r)
        square([w - 2 * r, l - 2 * r], center = true);
}

// Drafted solid slab (tapers by draft_deg over height h)
module drafted_body(w, l, h, r, draft_deg) {
    shrink = 2 * h * tan(draft_deg);
    scale_x = (w - shrink) / w;
    scale_y = (l - shrink) / l;
    linear_extrude(height = h, scale = [scale_x, scale_y])
        rrect(w, l, r);
}

// Bezel (front CNC plate at +Z)
module part_bezel() {
    z0 = body_h / 2 - bezel_t;
    color([0.24, 0.26, 0.30])
    difference() {
        translate([0, 0, z0])
            drafted_body(body_w, body_l, bezel_t, corner_r, bezel_draft_deg);

        // 74 x 74 mm flush display window
        translate([0, disp_center_y, z0 - 0.5])
            linear_extrude(bezel_t + 1.5)
                rrect(disp_win, disp_win, 2.0);

        // 80 x 58 mm backlit thumb QWERTY window
        translate([0, kb_center_y, z0 - 0.5])
            linear_extrude(bezel_t + 1.5)
                rrect(kb_w, kb_h, 2.5);

        // Front stereo speaker slots in top bezel
        for (sx = [-22, 22]) {
            translate([sx, body_l / 2 - 4.5, z0 - 0.5])
                linear_extrude(bezel_t + 1.5)
                    rrect(spk_slot_w, spk_slot_h, 0.9);
        }

        // Four corner M2.5 bezel-to-shell clearance holes
        for (bx = [-body_w / 2 + 6.5, body_w / 2 - 6.5])
            for (by = [-body_l / 2 + 6.5, body_l / 2 - 6.5])
                translate([bx, by, z0 - 0.5])
                    cylinder(d = 2.8, h = bezel_t + 1.5);
    }
}

// Rear polycarbonate shell (-Z to +Z-bezel_t)
module part_shell() {
    shell_h = body_h - bezel_t;
    z0 = -body_h / 2;
    color([0.14, 0.16, 0.20])
    difference() {
        union() {
            // Outer drafted shell
            difference() {
                translate([0, 0, z0])
                    drafted_body(body_w, body_l, shell_h, corner_r, shell_draft_deg);
                // Hollow interior cavity
                translate([0, 0, z0 + wall_t])
                    linear_extrude(shell_h)
                        rrect(body_w - 2 * wall_t, body_l - 2 * wall_t, max(1.0, corner_r - wall_t));
            }

            // Six M2.5 heat-set bosses (4 bezel-to-shell corners + 2 PCB posts)
            boss_pts = [
                [-body_w / 2 + 6.5, -body_l / 2 + 6.5],
                [ body_w / 2 - 6.5, -body_l / 2 + 6.5],
                [-body_w / 2 + 6.5,  body_l / 2 - 6.5],
                [ body_w / 2 - 6.5,  body_l / 2 - 6.5],
                [-34.0, -2.0],
                [ 34.0, -2.0]
            ];
            for (pt = boss_pts) {
                translate([pt[0], pt[1], z0 + wall_t])
                    cylinder(d = boss_od, h = shell_h - wall_t);
            }

            // Expansion bay floor tray with pogo + magnet shelf
            translate([0, bay_center_y, z0 + bay_depth])
                linear_extrude(2.0)
                    rrect(bay_w + 4.0, bay_l + 4.0, 2.0);
        }

        // Drill M2.5 heat-set insert bores from top (+Z) of each boss
        boss_pts = [
            [-body_w / 2 + 6.5, -body_l / 2 + 6.5],
            [ body_w / 2 - 6.5, -body_l / 2 + 6.5],
            [-body_w / 2 + 6.5,  body_l / 2 - 6.5],
            [ body_w / 2 - 6.5,  body_l / 2 - 6.5],
            [-34.0, -2.0],
            [ 34.0, -2.0]
        ];
        for (pt = boss_pts) {
            translate([pt[0], pt[1], z0 + shell_h - boss_depth])
                cylinder(d = boss_id, h = boss_depth + 1.0);
        }

        // Rear expansion bay window (62 x 72 mm, 10.2 mm deep, flush)
        translate([0, bay_center_y, z0 - 0.5])
            linear_extrude(bay_depth + 0.6)
                rrect(bay_w, bay_l, 2.0);

        // 20-pin pogo footprint (2.54 mm pitch, 2 rows x 10 pins) in bay floor
        for (row = [-0.5, 0.5])
            for (col = [0 : (pogo_pins / 2) - 1])
                translate([(col - 4.5) * pogo_pitch, bay_center_y - bay_l / 2 + 8.0 + row * pogo_pitch, z0 + bay_depth - 0.5])
                    cylinder(d = 1.4, h = 3.0);

        // Two 6 x 2 mm magnet pockets in bay floor
        for (mx = [-20.0, 20.0])
            translate([mx, bay_center_y + bay_l / 2 - 8.0, z0 + bay_depth - 0.1])
                cylinder(d = magnet_d, h = magnet_h + 0.2);

        // Coin-screw battery door recess on rear (-Z)
        translate([0, batt_center_y, z0 - 0.5])
            linear_extrude(batt_door_t + 0.6)
                rrect(batt_door_w, batt_door_l, 3.0);

        // --- TOP EDGE PORTS (+Y) ---
        // USB-C #1 (USB 2.0 HS OTG host)
        translate([-26.0, body_l / 2, 0.0])
            rotate([90, 0, 0])
                linear_extrude(wall_t + 4.0, center = true)
                    rrect(usbc_w, usbc_h, 1.4);

        // 4-pin JST-SH I2C connector
        translate([-10.0, body_l / 2, 0.0])
            rotate([90, 0, 0])
                linear_extrude(wall_t + 4.0, center = true)
                    square([jst_sh_w, jst_sh_h], center = true);

        // Recessed 2x10 2.54 mm shrouded header
        translate([18.0, body_l / 2, 0.0])
            rotate([90, 0, 0])
                linear_extrude(wall_t + 4.0, center = true)
                    square([hdr_2x10_w, hdr_2x10_h], center = true);

        // --- BOTTOM EDGE PORTS (-Y) ---
        // USB-C #2 (PD charging + UART debug)
        translate([0.0, -body_l / 2, 0.0])
            rotate([90, 0, 0])
                linear_extrude(wall_t + 4.0, center = true)
                    rrect(usbc_w, usbc_h, 1.4);

        // 3.5 mm TRRS jack
        translate([-22.0, -body_l / 2, 0.0])
            rotate([90, 0, 0])
                cylinder(d = trrs_d, h = wall_t + 4.0, center = true);

        // Microphone pinhole
        translate([18.0, -body_l / 2, 0.0])
            rotate([90, 0, 0])
                cylinder(d = mic_d, h = wall_t + 4.0, center = true);

        // --- LEFT EDGE PORTS (-X) ---
        // microSD (push-push)
        translate([-body_w / 2, -12.0, 0.0])
            rotate([0, 90, 0])
                linear_extrude(wall_t + 4.0, center = true)
                    square([sd_slot_h, sd_slot_l], center = true);

        // Battery cutoff slide switch
        translate([-body_w / 2, -32.0, 0.0])
            rotate([0, 90, 0])
                linear_extrude(wall_t + 4.0, center = true)
                    square([cutoff_sw_h, cutoff_sw_l], center = true);

        // --- RIGHT EDGE PORTS (+X) ---
        // BOOT and RESET pinholes
        for (ry = [-10.0, -20.0])
            translate([body_w / 2, ry, 0.0])
                rotate([0, 90, 0])
                    cylinder(d = pinhole_d, h = wall_t + 4.0, center = true);
    }
}

// Coin-screw battery door
module part_battery_door() {
    z0 = -body_h / 2;
    color([0.20, 0.22, 0.27])
    difference() {
        translate([0, batt_center_y, z0])
            linear_extrude(batt_door_t)
                rrect(batt_door_w - 0.6, batt_door_l - 0.6, 2.8);
        // Coin-screw slot
        translate([0, batt_center_y - batt_door_l / 2 + 8.0, z0 - 0.2])
            linear_extrude(1.4)
                rrect(coin_slot_l, coin_slot_w, 0.8);
    }
}

// Flush rear expansion bay module (62 x 72 x 10.2 mm)
module part_bay_module() {
    z0 = -body_h / 2;
    color([0.85, 0.56, 0.08])
    difference() {
        translate([0, bay_center_y, z0])
            linear_extrude(bay_depth - 0.2)
                rrect(bay_w - 0.6, bay_l - 0.6, 1.8);
        // Two captive M2 fastener counterbores
        for (mx = [-22.0, 22.0])
            translate([mx, bay_center_y - bay_l / 2 + 6.0, z0 - 0.2])
                cylinder(d = 3.8, h = 2.4);
    }
}

// Selector
if (part == "bezel") {
    part_bezel();
} else if (part == "shell") {
    part_shell();
} else if (part == "battery_door") {
    part_battery_door();
} else if (part == "bay_module") {
    part_bay_module();
} else {
    translate([0, 0, explode]) part_bezel();
    part_shell();
    translate([0, 0, -explode]) part_battery_door();
    translate([0, 0, -explode * 1.4]) part_bay_module();
}
