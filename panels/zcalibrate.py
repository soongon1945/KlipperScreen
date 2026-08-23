import logging

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Pango

from ks_includes.screen_panel import ScreenPanel
from ks_includes.widgets.combo import ComboBoxPlus


class Panel(ScreenPanel):
    widgets = {}
    distances = [".01", ".05", ".1", ".5", "1", "5"]
    distance = distances[-2]

    def __init__(self, screen, title):
        title = title or _("Z Calibrate")
        super().__init__(screen, title)
        # ZMAX_PROBE_CALIBRATE uses ACCEPT/ABORT confirmation without
        # registering as a manual_probe in status, so we track this mode.
        self._waiting_for_zmax_confirm = False
        # Track the currently selected calibration command explicitly so mode
        # decisions do not depend on transient ComboBox state after mode switches.
        self._selected_command = None
        self.initialize_mesh_params()
        self.initialize_probe_params()
        self.setup_ui()

    def initialize_mesh_params(self):
        self.mesh_min = []
        self.mesh_max = []
        self.mesh_radius = None
        self.mesh_origin = [0, 0]
        self.zero_ref = []
        if "BED_MESH_CALIBRATE" not in self._printer.available_commands:
            return
        mesh = self._printer.get_config_section("bed_mesh")
        if "mesh_radius" in mesh:
            self.mesh_radius = float(mesh["mesh_radius"])
            if "mesh_origin" in mesh:
                self.mesh_origin = self._csv_to_array(mesh["mesh_origin"])
        elif "mesh_min" in mesh and "mesh_max" in mesh:
            self.mesh_min = self._csv_to_array(mesh["mesh_min"])
            self.mesh_max = self._csv_to_array(mesh["mesh_max"])
        elif "min_x" in mesh and "min_y" in mesh and "max_x" in mesh and "max_y" in mesh:
            self.mesh_min = [float(mesh["min_x"]), float(mesh["min_y"])]
            self.mesh_max = [float(mesh["max_x"]), float(mesh["max_y"])]
        if "zero_reference_position" in self._printer.get_config_section("bed_mesh"):
            self.zero_ref = self._csv_to_array(mesh["zero_reference_position"])

    def initialize_probe_params(self):
        self.z_hop_speed = 15.0
        self.z_hop = 5.0
        self._last_z_position = None
        self._probe_calibrate_bed_z = None
        self._pending_zmax_position = None
        self.probe = self._printer.get_probe()
        if self.probe:
            self.x_offset = float(self.probe.get("x_offset", 0.0))
            self.y_offset = float(self.probe.get("y_offset", 0.0))
            self.z_offset = float(self.probe["z_offset"])
            if "sample_retract_dist" in self.probe:
                self.z_hop = float(self.probe["sample_retract_dist"])
            if "speed" in self.probe:
                self.z_hop_speed = float(self.probe["speed"])
        else:
            self.x_offset = 0.0
            self.y_offset = 0.0
            self.z_offset = 0.0
        stepper_z = (
            self._printer.get_config_section("stepper_z")
            if self._printer.config_section_exists("stepper_z") else {}
        )
        position_endstop = stepper_z.get("position_endstop")
        self.z_position_endstop = (
            float(position_endstop) if position_endstop is not None else None
        )
        z_max_position = self.probe.get("z_max_position") if self.probe else None
        self.z_max_position = (
            float(z_max_position) if z_max_position is not None else None
        )
        self.bmc_points = self._printer.get_stat("bed_mesh", "bmc_points") or []
        logging.info(f"Offset X:{self.x_offset} Y:{self.y_offset} Z:{self.z_offset}")

    def setup_ui(self):
        self.widgets["zposition"] = Gtk.Label(label="Z: ?")
        self.widgets["zoffset"] = Gtk.Label(label="?")

        pos = Gtk.Grid(row_homogeneous=True, column_homogeneous=True)
        pos.attach(self.widgets["zposition"], 0, 1, 2, 1)

        if self.probe or self.z_position_endstop is not None:
            self.widgets["offset_name"] = Gtk.Label()
            self.widgets["zoffset_saved"] = Gtk.Label()
            pos.attach(self.widgets["offset_name"], 0, 2, 2, 1)
            pos.attach(Gtk.Label(label=_("Saved")), 0, 3, 1, 1)
            pos.attach(Gtk.Label(label=_("New")), 1, 3, 1, 1)
            pos.attach(self.widgets["zoffset_saved"], 0, 4, 1, 1)
            pos.attach(self.widgets["zoffset"], 1, 4, 1, 1)

        for label in pos.get_children():
            if isinstance(label, Gtk.Label):
                label.set_ellipsize(Pango.EllipsizeMode.END)

        self.buttons = {
            "zpos": self._gtk.Button("z-farther", _("Raise Nozzle"), "color4"),
            "zneg": self._gtk.Button("z-closer", _("Lower Nozzle"), "color1"),
            "start": self._gtk.Button("resume", _("Start"), "color3"),
            "complete": self._gtk.Button("complete", _("Accept"), "color3"),
            "cancel": self._gtk.Button("cancel", _("Abort"), "color2"),
        }

        self.buttons["zpos"].connect("clicked", self.move, "+")
        self.buttons["zneg"].connect("clicked", self.move, "-")
        self.buttons["complete"].connect("clicked", self.accept)
        self.buttons["cancel"].connect("clicked", self.abort)
        self.buttons["start"].connect("clicked", self.start_calibration)

        self.dropdown = ComboBoxPlus(model=self.set_commands())
        self.dropdown.connect("changed", self.on_dropdown_change)
        renderer_text = Gtk.CellRendererText()
        renderer_text.set_property("ellipsize", Pango.EllipsizeMode.END)
        self.dropdown.pack_start(renderer_text, True)
        self.dropdown.add_attribute(renderer_text, "text", 1)
        self.dropdown.set_active(0)
        active_iter = self.dropdown.get_active_iter()
        if active_iter is not None:
            self._selected_command = self.dropdown.get_model()[active_iter][0]
        self._update_offset_labels()

        distgrid = Gtk.Grid()
        for j, i in enumerate(self.distances):
            self.widgets[i] = self._gtk.Button(label=i)
            self.widgets[i].set_direction(Gtk.TextDirection.LTR)
            self.widgets[i].connect("clicked", self.change_distance, i)
            ctx = self.widgets[i].get_style_context()
            ctx.add_class("horizontal_togglebuttons")
            if i == self.distance:
                ctx.add_class("horizontal_togglebuttons_active")
            distgrid.attach(self.widgets[i], j, 0, 1, 1)

        self.widgets["move_dist"] = Gtk.Label(_("Move Distance (mm)"))
        distances = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        distances.pack_start(self.widgets["move_dist"], True, True, 0)
        distances.pack_start(distgrid, True, True, 0)

        start_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        start_box.pack_start(self.buttons["start"], True, True, 0)
        start_box.pack_start(self.dropdown, True, True, 0)

        grid = Gtk.Grid(column_homogeneous=True)
        if self._screen.vertical_mode:
            zpos_row, zneg_row = (
                (2, 1)
                if self._config.get_config()["main"].getboolean("invert_z", False)
                else (1, 2)
            )
            grid.attach(self.buttons["zpos"], 0, zpos_row, 1, 1)
            grid.attach(self.buttons["zneg"], 0, zneg_row, 1, 1)
            grid.attach(start_box, 0, 0, 1, 1)
            grid.attach(pos, 1, 0, 1, 1)
            grid.attach(self.buttons["complete"], 1, 1, 1, 1)
            grid.attach(self.buttons["cancel"], 1, 2, 1, 1)
            grid.attach(distances, 0, 3, 2, 1)
        else:
            zpos_row, zneg_row = (
                (1, 0)
                if self._config.get_config()["main"].getboolean("invert_z", False)
                else (0, 1)
            )
            grid.attach(self.buttons["zpos"], 0, zpos_row, 1, 1)
            grid.attach(self.buttons["zneg"], 0, zneg_row, 1, 1)
            grid.attach(start_box, 1, 0, 1, 1)
            grid.attach(pos, 1, 1, 1, 1)
            grid.attach(self.buttons["complete"], 2, 0, 1, 1)
            grid.attach(self.buttons["cancel"], 2, 1, 1, 1)
            grid.attach(distances, 0, 2, 3, 1)

        self.content.add(grid)

    def on_dropdown_change(self, dropdown):
        model = dropdown.get_model()
        iterable = dropdown.get_active_iter()
        if len(model) == 0 or iterable is None:
            return
        selected = model[iterable][0]
        self._selected_command = selected
        self._last_z_position = None
        self._probe_calibrate_bed_z = None
        if self._waiting_for_zmax_confirm and "ZMAX_PROBE_CALIBRATE" not in selected:
            self._waiting_for_zmax_confirm = False
        self._update_offset_labels()
        logging.debug(f"Selected {selected}")

    def set_commands(self):
        # Keep the executable command separate from its translated display
        # label so localization cannot change calibration behavior.
        commands = Gtk.ListStore(str, str)

        if self._printer.config_section_exists("stepper_z") \
                and not self._printer.get_config_section("stepper_z")['endstop_pin'].startswith("probe"):
            if "Z_ENDSTOP_CALIBRATE" in self._printer.available_commands:
                commands.append((
                    "Z_ENDSTOP_CALIBRATE",
                    _("Platform and nozzle offset"),
                ))
        probe_config = self._printer.get_config_section("probe")
        # A physical Z endstop does not make an independent leveling probe's
        # nozzle offset optional.  Expose its calibration on mixed machines
        # such as K400 instead of limiting it to probe:z_virtual_endstop.
        if probe_config and "PROBE_CALIBRATE" in self._printer.available_commands:
            commands.append((
                "PROBE_CALIBRATE",
                _("Z probe and nozzle offset"),
            ))
        if "zmax_pin" in probe_config.keys() and "ZMAX_PROBE_CALIBRATE" in self._printer.available_commands:
            commands.append((
                "ZMAX_PROBE_CALIBRATE PROBE_SPEED=10 SAVE=1",
                _("Platform Z height calibration"),
            ))
        if self._printer.config_section_exists("stepper_z") \
                and self._printer.get_config_section("stepper_z")['endstop_pin'].startswith("probe"):
            if "Z_ENDSTOP_CALIBRATE" in self._printer.available_commands:
                commands.append((
                    "Z_ENDSTOP_CALIBRATE",
                    _("Platform and nozzle offset"),
                ))
            if "BED_MESH_CALIBRATE" in self._printer.available_commands:
                command = "BED_MESH_CALIBRATE METHOD=manual"
                commands.append((command, command))
            if "DELTA_CALIBRATE" in self._printer.available_commands:
                commands.append(("DELTA_CALIBRATE", "DELTA_CALIBRATE"))
                command = "DELTA_CALIBRATE METHOD=manual"
                commands.append((command, command))
            if "AXIS_TWIST_COMPENSATION_CALIBRATE" in self._printer.available_commands:
                command = "AXIS_TWIST_COMPENSATION_CALIBRATE"
                commands.append((command, command))

        # Custom commands
        if self.ks_printer_cfg is not None:
            if custom_config := self.ks_printer_cfg.get("zcalibrate_custom_commands", None):
                custom_commands = [str(i.strip()) for i in custom_config.split(",")]
                for command in custom_commands:
                    commands.append((command, command))

        logging.info(f"Available commands for calibration: {[row[0] for row in commands]}")
        return commands

    def rebuild_commands(self):
        if len(self.dropdown.get_model()) > 0:
            return
        new_model = self.set_commands()
        self.dropdown.set_model(new_model)
        self.dropdown.set_active(0)

    @staticmethod
    def _csv_to_array(string):
        return [float(i.strip()) for i in string.split(",")]

    def start_calibration(self, widget):
        model = self.dropdown.get_model()
        if len(model) == 0:
            self._screen.show_popup_message(_("Calibration commands not available yet"))
            return
        iterable = self.dropdown.get_active_iter()
        if iterable is None:
            self._screen.show_popup_message("Unknown error with dropdown")
            return
        command = self._selected_command
        if command is None:
            command = model[iterable][0]

        # If a previous calibration is still running, Klipper rejects a new
        # manual-probe command. Abort first so operators can restart without
        # leaving the probe state stuck and without restarting Klipper.
        if self._printer.get_stat("manual_probe", "is_active"):
            logging.info("Manual probe already active; aborting before restart")
            self._screen._ws.api.gcode_script("ABORT")
            self._screen.show_popup_message(_("Aborting previous probe calibration, start again"))
            return

        self._last_z_position = None
        self._probe_calibrate_bed_z = None
        self._update_offset_labels()
        self.buttons_homing()
        script = ["SET_GCODE_OFFSET Z=0"]
        if self._printer.config_section_exists("bed_mesh"):
            script.append("BED_MESH_CLEAR")
        #if self._printer.get_stat("toolhead", "homed_axes") != "xyz":
        #    self._screen._ws.api.gcode_script("G28")
        #self._move_to_position(*self._get_calibration_location())
        script.append("G28")
        if self._printer.config_section_exists("bed_mesh"):
            # A machine homing override may reload the default mesh during G28.
            # Clear it again so physical Z calibration does not bake a local
            # mesh correction into position_endstop and apply it twice in print.
            script.append("BED_MESH_CLEAR")
        script.extend(("G0 Z10 F300", "G0 X0 Y0 F1000"))
        self.bmc_points = self._printer.get_stat('bed_mesh', 'bmc_points')
        #if "Z_ENDSTOP_CALIBRATE" in command:
        #    x_offset = y_offset = None
        #    if self.probe:
        #        if "x_offset" in self.probe:
        #            x_offset = float(self.probe['x_offset'])
        #        if "y_offset" in self.probe:
        #            y_offset = float(self.probe['y_offset'])
        #    if self.bmc_points[0][0] is not None and self.bmc_points[0][1] is not None:
        #        if self._printer.config_section_exists("extruder1"):
        #            self._screen._ws.api.gcode_script(f'G0 X{self.bmc_points[0][0]} Y{self.bmc_points[0][1]} F1000')
        #        else:
        #            self._screen._ws.api.gcode_script(f'G0 X{self.bmc_points[0][0] - x_offset} Y{self.bmc_points[0][1] - y_offset} F1000')
        if "ZMAX_PROBE_CALIBRATE" in command:
            self._pending_zmax_position = None
            self._update_offset_labels()
        script.append(command)
        # Keep preparation and calibration in one Klipper script. If homing or
        # positioning fails, command dispatch stops before the upward probe.
        self._screen._ws.api.gcode_script(
            "\n".join(script), self._on_calibration_start_complete
        )

    def _on_calibration_start_complete(self, response, method, params):
        if "error" in response:
            self.buttons_not_calibrating()
        elif self._is_zmax_selected():
            self.buttons_zmax_confirming()
        else:
            # The script returns only after Z_ENDSTOP_CALIBRATE or
            # PROBE_CALIBRATE has registered TESTZ.  Enable manual controls
            # here instead of depending solely on a later incremental
            # manual_probe status update, which may not reach this panel.
            self.buttons_calibrating()

    def _move_to_position(self, x, y):
        if not x or not y:
            self._screen.show_popup_message(_("Error: Couldn't get a position to probe"))
            return
        logging.info(f"Lifting Z: {self.z_hop}mm {self.z_hop_speed}mm/s")
        self._screen._ws.api.gcode_script(f"G91\nG0 Z{self.z_hop} F{self.z_hop_speed * 60}")
        logging.info(f"Moving to X:{x} Y:{y}")
        self._screen._ws.api.gcode_script(f"G90\nG0 X{x} Y{y} F3000")

    def _get_calibration_location(self):
        if self.ks_printer_cfg is not None:
            x = self.ks_printer_cfg.getfloat("calibrate_x_position", None)
            y = self.ks_printer_cfg.getfloat("calibrate_y_position", None)
            if x and y:
                logging.debug(f"Using KS configured position: {x}, {y}")
                return x, y

        if self.zero_ref:
            logging.debug(f"Using zero reference position: {self.zero_ref}")
            return self.zero_ref[0] - self.x_offset, self.zero_ref[1] - self.y_offset

        if (
            "safe_z_home" in self._printer.get_config_section_list()
            and "Z_ENDSTOP_CALIBRATE" not in self._printer.available_commands
        ):
            return self._get_safe_z()
        if self.mesh_radius or "delta" in self._printer.get_config_section("printer")["kinematics"]:
            logging.info(f"Round bed calibrating at {self.mesh_origin}")
            return self.mesh_origin[0] - self.x_offset, self.mesh_origin[1] - self.y_offset

        x, y = self._calculate_position()
        return x, y

    def _get_safe_z(self):
        safe_z = self._printer.get_config_section("safe_z_home")
        safe_z_xy = self._csv_to_array(safe_z["home_xy_position"])
        logging.debug(f"Using safe_z {safe_z_xy[0]}, {safe_z_xy[1]}")
        if "z_hop" in safe_z:
            self.z_hop = float(safe_z["z_hop"])
        if "z_hop_speed" in safe_z:
            self.z_hop_speed = float(safe_z["z_hop_speed"])
        return safe_z_xy[0], safe_z_xy[1]

    def _calculate_position(self):
        if self.mesh_max and self.mesh_min:
            mesh_mid_x = (self.mesh_min[0] + self.mesh_max[0]) / 2
            mesh_mid_y = (self.mesh_min[1] + self.mesh_max[1]) / 2
            logging.debug(f"Probe in the mesh center X:{mesh_mid_x} Y:{mesh_mid_y}")
            return mesh_mid_x - self.x_offset, mesh_mid_y - self.y_offset
        try:
            mid_x = float(self._printer.get_config_section("stepper_x")["position_max"]) / 2
            mid_y = float(self._printer.get_config_section("stepper_y")["position_max"]) / 2
        except KeyError:
            logging.error("Couldn't get max position from stepper_x and stepper_y")
            return None, None

        for point in self.bmc_points:
            if (
                not isinstance(point, (list, tuple))
                or len(point) < 2
                or not all(isinstance(value, (int, float)) for value in point[:2])
            ):
                continue
            # The custom Klipper fork exposes the generated mesh points.  Use
            # the first valid point only when no explicit calibration location
            # or rectangular mesh center is available.
            return (
                point[0] - self.x_offset,
                point[1] - self.y_offset,
            )

        logging.debug(f"Probe in the center X:{mid_x} Y:{mid_y}")
        return mid_x - self.x_offset, mid_y - self.y_offset

    def activate(self):
        if self._printer.get_stat("probe", "zmax_calibration_pending"):
            self._waiting_for_zmax_confirm = True
            self._pending_zmax_position = self._printer.get_stat(
                "probe", "zmax_pending_position"
            )
            self._update_offset_labels()
            self.buttons_zmax_confirming()
        elif self._printer.get_stat("manual_probe", "is_active"):
            self.buttons_calibrating()
        else:
            self.buttons_not_calibrating()

    def process_update(self, action, data):
        if action == "notify_status_update":
            if self._printer.get_stat("toolhead", "homed_axes") != "xyz":
                self.widgets["zposition"].set_text("Z: ?")
            elif "gcode_move" in data and "gcode_position" in data["gcode_move"]:
                self.update_position(data["gcode_move"]["gcode_position"])
            if "manual_probe" in data:
                z_position = data["manual_probe"].get("z_position")
                if z_position is not None:
                    # This is the same kinematic Z consumed by Klipper's
                    # Z_ENDSTOP_CALIBRATE finalize calculation.
                    self.update_position((0.0, 0.0, z_position))
                if data["manual_probe"]["is_active"]:
                    self.buttons_calibrating()
                else:
                    self.buttons_not_calibrating()
            probe_data = data.get("probe", {})
            calibrate_bed_z = probe_data.get("probe_calibrate_bed_z")
            if calibrate_bed_z is not None:
                self._probe_calibrate_bed_z = float(calibrate_bed_z)
                self._update_offset_labels()
            if probe_data.get("zmax_calibration_pending"):
                self._waiting_for_zmax_confirm = True
                self._pending_zmax_position = probe_data.get(
                    "zmax_pending_position"
                )
                self._update_offset_labels()
                self.buttons_zmax_confirming()
            elif self._waiting_for_zmax_confirm:
                self.buttons_zmax_confirming()
            if len(self.dropdown.get_model()) == 0 and self._printer.available_commands:
                self.rebuild_commands()
        elif action == "notify_gcode_response":
            if "out of range" in data.lower():
                self._screen.show_popup_message(data)
                logging.info(data)
            elif "z max position is" in data.lower():
                self._screen.show_popup_message(data)
                measured = data.lower().split("z max position is", 1)[1]
                try:
                    self._pending_zmax_position = float(
                        measured.split()[0].rstrip(".")
                    )
                except (IndexError, ValueError):
                    logging.warning(f"Unable to parse Z max position: {data}")
                self._waiting_for_zmax_confirm = True
                self._update_offset_labels()
                self.buttons_zmax_confirming()
                logging.info(data)
            elif "fail" in data.lower() and "use testz" in data.lower():
                self._screen.show_popup_message(_("Failed, adjust position first"))
                logging.info(data)
        return

    def update_position(self, position):
        self.widgets["zposition"].set_text(f"Z: {position[2]:.3f}")
        self._last_z_position = position[2]
        self._update_offset_labels()

    def _is_z_endstop_selected(self):
        return (
            self._selected_command is not None
            and "Z_ENDSTOP_CALIBRATE" in self._selected_command
        )

    def _is_probe_selected(self):
        return (
            self._selected_command is not None
            and self._selected_command.startswith("PROBE_CALIBRATE")
        )

    def _update_offset_labels(self):
        if "zoffset_saved" not in self.widgets:
            return
        if self._is_zmax_selected():
            # SAVE=1 persists the measured upper reference as
            # [probe].z_max_position after ACCEPT and SAVE_CONFIG.
            self.widgets["offset_name"].set_text(_("Z Max") + ": ")
            self.widgets["zoffset_saved"].set_text(
                f"{self.z_max_position:.3f}"
                if self.z_max_position is not None else "?"
            )
            self.widgets["zoffset"].set_text(
                f"{self._pending_zmax_position:.3f}"
                if self._pending_zmax_position is not None else "?"
            )
            return
        if self._is_z_endstop_selected():
            # Z_ENDSTOP_CALIBRATE saves position_endstop, not probe.z_offset.
            # Mirror Klipper's z_endstop_finalize formula so the value shown
            # to the operator is the value SAVE_CONFIG will persist.
            self.widgets["offset_name"].set_text(_("Endstop") + ": ")
            if self.z_position_endstop is None:
                self.widgets["zoffset_saved"].set_text("?")
                self.widgets["zoffset"].set_text("?")
                return
            self.widgets["zoffset_saved"].set_text(
                f"{self.z_position_endstop:.3f}"
            )
            if self._last_z_position is None:
                self.widgets["zoffset"].set_text("?")
            else:
                new_endstop = self.z_position_endstop - self._last_z_position
                self.widgets["zoffset"].set_text(f"{new_endstop:.3f}")
            return
        if self._is_probe_selected():
            # Match ProbeCommandHelper.probe_calibrate_finalize exactly:
            # saved offset - manual nozzle Z + automatic probe bed Z.
            self.widgets["offset_name"].set_text(_("Probe Offset") + ": ")
            self.widgets["zoffset_saved"].set_text(f"{self.z_offset:.3f}")
            if (
                self._last_z_position is None
                or self._probe_calibrate_bed_z is None
            ):
                self.widgets["zoffset"].set_text("?")
            else:
                new_offset = (
                    self.z_offset
                    - self._last_z_position
                    + self._probe_calibrate_bed_z
                )
                self.widgets["zoffset"].set_text(f"{new_offset:.3f}")
            return
        self.widgets["offset_name"].set_text(_("Probe Offset") + ": ")
        self.widgets["zoffset_saved"].set_text(f"{self.z_offset:.3f}")
        if self._last_z_position is None:
            self.widgets["zoffset"].set_text("?")
        else:
            self.widgets["zoffset"].set_text(
                f"{abs(self._last_z_position - self.z_offset):.3f}"
            )

    def change_distance(self, widget, distance):
        logging.info(f"### Distance {distance}")
        self.widgets[f"{self.distance}"].get_style_context().remove_class(
            "horizontal_togglebuttons_active"
        )
        self.widgets[f"{distance}"].get_style_context().add_class("horizontal_togglebuttons_active")
        self.distance = distance

    def move(self, widget, direction):
        self._screen._ws.api.gcode_script(f"TESTZ Z={direction}{self.distance}")

    def _is_zmax_selected(self):
        return self._selected_command is not None and "ZMAX_PROBE_CALIBRATE" in self._selected_command

    def accept(self, widget):
        logging.info("Accepting Z position")
        # ZMAX calibration leaves the carriage at the upper endstop. Home only
        # after its result is saved; other calibration modes must keep position.
        if self._is_zmax_selected():
            self.buttons_homing()
            self._screen._ws.api.gcode_script(
                "ACCEPT\nG28", self._on_homing_complete
            )
        else:
            self._screen._ws.api.gcode_script("ACCEPT")
            if (
                self._selected_command is not None
                and self._selected_command.startswith("PROBE_CALIBRATE")
            ):
                # Saved meshes contain probe results calculated with the old
                # z_offset.  They must be regenerated after SAVE_CONFIG reloads
                # the new value or first-layer height will use a stale baseline.
                self._screen.show_popup_message(
                    _("Save and restart, then recalibrate the bed mesh")
                )
        self._waiting_for_zmax_confirm = False

    def abort(self, widget):
        # The same ZMAX recovery is required after cancellation, but a normal
        # manual-probe abort must not unexpectedly home the whole machine.
        is_zmax = self._is_zmax_selected()
        script = "ABORT\nG28" if is_zmax else "ABORT"
        self._screen._confirm_send_action(
            widget,
            _("Are you sure you want to stop the calibration?"),
            "printer.gcode.script",
            {"script": script},
            self.buttons_homing if is_zmax else None,
            self._on_homing_complete if is_zmax else None,
        )

    def _on_homing_complete(self, response, method, params):
        self._waiting_for_zmax_confirm = False
        self.buttons_not_calibrating()

    def buttons_homing(self):
        # G28 moves every homed axis. Keep all calibration actions insensitive
        # until its request completes so touchscreen taps cannot enqueue TESTZ,
        # ACCEPT, or ABORT against a moving carriage.
        self.buttons["start"].set_sensitive(False)
        self.dropdown.set_sensitive(False)
        for name in ("zpos", "zneg", "complete", "cancel"):
            self.buttons[name].set_sensitive(False)

    def buttons_zmax_confirming(self):
        # Klipper's ZMAX confirmation registers only ACCEPT and ABORT. It does
        # not expose TESTZ because moving after the upper switch triggers would
        # be unmonitored and could invalidate the measured maximum position.
        self.buttons["start"].set_sensitive(False)
        self.dropdown.set_sensitive(False)
        self.buttons["zpos"].set_sensitive(False)
        self.buttons["zneg"].set_sensitive(False)
        self.buttons["complete"].set_sensitive(True)
        self.buttons["complete"].get_style_context().add_class("color3")
        self.buttons["cancel"].set_sensitive(True)
        self.buttons["cancel"].get_style_context().add_class("color2")

    def buttons_calibrating(self):
        self.buttons["start"].get_style_context().remove_class("color3")
        self.buttons["start"].set_sensitive(False)
        self.dropdown.set_sensitive(False)

        self.buttons["zpos"].set_sensitive(True)
        self.buttons["zpos"].get_style_context().add_class("color4")
        self.buttons["zneg"].set_sensitive(True)
        self.buttons["zneg"].get_style_context().add_class("color1")
        self.buttons["complete"].set_sensitive(True)
        self.buttons["complete"].get_style_context().add_class("color3")
        self.buttons["cancel"].set_sensitive(True)
        self.buttons["cancel"].get_style_context().add_class("color2")

    def buttons_not_calibrating(self):
        self.buttons["start"].get_style_context().add_class("color3")
        self.buttons["start"].set_sensitive(True)
        self.dropdown.set_sensitive(True)

        self.buttons["zpos"].set_sensitive(False)
        self.buttons["zpos"].get_style_context().remove_class("color4")
        self.buttons["zneg"].set_sensitive(False)
        self.buttons["zneg"].get_style_context().remove_class("color1")
        self.buttons["complete"].set_sensitive(False)
        self.buttons["complete"].get_style_context().remove_class("color3")
        self.buttons["cancel"].set_sensitive(False)
        self.buttons["cancel"].get_style_context().remove_class("color2")
