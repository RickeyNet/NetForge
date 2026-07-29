"""FTD setup tab: pre-stage (day-0 wizard + FDM API) and pre-ship."""

import os
import re
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import ttk, filedialog
from typing import Any

from netforge.data.storage import load_json, save_json
from netforge.serial_common import (
    BAUD_RATES,
    open_console_port,
    refresh_com_ports,
)
from netforge.ui.theme import C
from netforge.ui.widgets import PanedWindow, ScrollFrame
from netforge.ui.helpers import (
    _ask,
    _attach_context_menu,
    _dialog,
    _scrolled_text,
)
from netforge.ui.win_theme import _apply_icon
from netforge.ftd.console import (
    CHANGE_IP_IDLE_TIMEOUT,
    CHANGE_IP_TIMEOUT,
    ERASE_TIMEOUT,
    LOGIN_RULE_NAMES,
    PRESHIP_CAPTURE_CMDS,
    PRESHIP_IDLE_TIMEOUT,
    PRESHIP_TIMEOUT,
    SETUP_IDLE_TIMEOUT,
    SETUP_TIMEOUT,
    ExpectSession,
    capture_command,
    capture_login_rules,
    change_mgmt_ip_rules,
    erase_config_rules,
    initial_setup_rules,
    preship_rules,
)
from netforge.ftd.fdm_api import (
    FdmClient,
    FdmError,
    FdmStopped,
    decrypt_private_key_pem,
)
from netforge.push_errors import LineErrorScanner
from netforge.validate import field_errors, subnet_error


class FtdTab(ttk.Frame):
    """Automate FTD staging, split into pre-stage and pre-ship.

    Pre-stage (before customer site info):
      Sub-tab 1 drives the console first-boot wizard over a serial cable
      (login, password change, connect ftd, EULA, management network).
      Sub-tab 2 talks to the FDM REST API over the management port to do
      the steps the config guide does in the web GUI: accept the EULA /
      skip device setup, start the 90-day evaluation, deploy, and
      upload + run a firmware upgrade.

    Pre-ship (after customer site info is obtained):
      Sub-tab 3 goes back over the console to register the FMC manager,
      run the management-data-interface wizard, optionally disable or
      statically configure management0, then captures show output to a
      text file named with the date, site name, and S rack number.
    """

    # Status light: (colour, word) by lifecycle state. Fixed traffic-light
    # colours rather than theme keys, so the meaning reads the same on
    # every theme (some themes even swap their red/green).
    _STATE_INFO = {
        "idle":     ("#c0392b", "Idle"),       # red    - nothing running
        "starting": ("#e1a90a", "Starting…"),  # amber  - opening / connecting
        "running":  ("#27ae60", "Running"),     # green  - operation active
    }

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app        = app
        self.parent     = parent
        # Callbacks marshal UI updates via self.dlg.after(...) and pass
        # self.dlg as the filedialog parent; the tab frame itself now
        # plays the role the Toplevel dialog used to.
        self.dlg        = self
        self._worker    = None
        self._stop_flag = False
        self._busy      = False
        self._closing   = False
        self._ser       = None
        # Saved field profiles (IPs, masks, passwords, ...) keyed by name.
        self._profiles  = load_json("ftd_profiles.json", {})
        # Transcript scrubbing state (set per operation in _begin).
        self._active_secrets = []
        self._holdback       = 0
        self._carry          = ""

        try:
            import serial            # noqa: F401  (probe only)
            import serial.tools.list_ports  # noqa: F401
        except ImportError:
            ttk.Label(
                self,
                text="The 'pyserial' package is required for FTD console "
                     "automation.\n\nInstall it with:  pip install pyserial",
                style="Hint.TLabel", justify="left",
                wraplength=560).pack(anchor="w", padx=16, pady=16)
            return

        self._build_ui()
        self.bind("<Destroy>", self._on_destroy)

    # --------------------------------------------------------------- UI
    def _build_ui(self):
        tk.Frame(self, bg=C["accent"], height=3).pack(fill="x")

        inner = ttk.Frame(self, padding=(16, 12, 16, 14))
        inner.pack(fill="both", expand=True)

        ttk.Label(inner, text="Firewall Config",
                  style="Sec.TLabel").pack(anchor="w")
        ttk.Label(inner,
                  text="Provisions Cisco Firepower Threat Defense (FTD) "
                       "firewalls from factory-default to site-ready. It "
                       "drives the console cable for the day-0 wizard and "
                       "the FDM/FMC REST APIs for the rest, so a box can be "
                       "brought up, upgraded, and handed to its "
                       "manager without clicking through the GUI by hand.",
                  style="Hint.TLabel", wraplength=560,
                  justify="left").pack(anchor="w", pady=(2, 6))
        ttk.Label(inner,
                  text="Pre-stage (before customer info): step 1 runs "
                       "the day-0 wizard over the console cable; step 2 "
                       "does the FDM (web GUI) steps over its REST API: "
                       "EULA / 90-day evaluation, deploy, and firmware "
                       "upgrade. Pre-ship (after customer info): step 3 "
                       "registers the FMC manager, sets up the "
                       "management interfaces, and captures the device "
                       "config for the site records.",
                  style="Hint.TLabel", wraplength=560,
                  justify="left").pack(anchor="w", pady=(2, 8))

        # Split the body with a movable divider: controls on the left,
        # transcript on the right. The left column is scrollable so its
        # fields and action buttons stay reachable when the window is
        # short; the transcript keeps its own scrollbar on the right.
        body = PanedWindow(inner, orient="horizontal")
        body.pack(fill="both", expand=True)
        self._paned = body
        self._left_sf = left_sf = ScrollFrame(body)
        body.add(left_sf, weight=3)
        left = left_sf.inner
        right = ttk.Frame(body)
        body.add(right, weight=2)

        # Console connection, shared by the serial tabs (1 and 3).
        conn = ttk.Frame(left)
        conn.pack(fill="x", pady=(0, 4))
        ttk.Label(conn, text="COM Port", width=22, anchor="w").grid(
            row=0, column=0, sticky="w", padx=4, pady=2)
        self.port_cb = ttk.Combobox(conn, width=28, state="readonly")
        self.port_cb.grid(row=0, column=1, sticky="ew", padx=4, pady=2)
        ttk.Button(conn, text="Refresh",
                   command=self._refresh_ports).grid(
            row=0, column=2, padx=4, pady=2, sticky="w")
        ttk.Label(conn, text="Baud", width=22, anchor="w").grid(
            row=1, column=0, sticky="w", padx=4, pady=2)
        self.baud_cb = ttk.Combobox(
            conn, width=28, state="readonly", values=list(BAUD_RATES))
        self.baud_cb.set("9600")
        self.baud_cb.grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        conn.columnconfigure(1, weight=1)

        nb = ttk.Notebook(left)
        nb.pack(fill="x")
        self._provision_nb = nb
        self._build_console_tab(nb)
        self._build_fdm_tab(nb)
        self._build_preship_tab(nb)
        # ttk.Notebook otherwise sizes itself to its tallest tab (Location
        # Config, with many more fields) even while a shorter one (Initial
        # Console Config) is showing - that dead space then makes the
        # ScrollFrame think the column needs to scroll. Shrink the
        # notebook to match whichever tab is actually selected.
        nb.bind("<<NotebookTabChanged>>", self._resize_provision_nb)
        self.after_idle(self._resize_provision_nb)
        # Built after the tabs (their fields must exist), but shown with
        # the connection settings since a profile spans every tab.
        self._build_profile_bar(left, before=nb)
        # actions_run_btn is deliberately NOT here - like stop_btn, it
        # must stay clickable while busy (it doubles as a Stop trigger).
        self._action_btns = (self.setup_btn, self.change_ip_btn,
                             self.erase_btn,
                             self.actions_mb,
                             self.webcert_btn, self.upgrade_btn,
                             self.preship_btn, self.capture_btn)

        # Status line: a coloured light shows state at a glance - red =
        # idle, amber = starting/connecting, green = running - beside the
        # state word and the detailed message.
        idle_color, idle_word = self._STATE_INFO["idle"]
        status_row = ttk.Frame(left)
        status_row.pack(fill="x", pady=(10, 0))
        self.status_light = tk.Canvas(status_row, width=14, height=14,
                                      highlightthickness=0, bd=0,
                                      bg=C["bg"])
        self._light_dot = self.status_light.create_oval(
            2, 2, 12, 12, outline="", fill=idle_color)
        self.status_light.pack(side="left", padx=(0, 6))
        self.state_var = tk.StringVar(value=idle_word)
        self.state_lbl = ttk.Label(status_row, textvariable=self.state_var)
        self.state_lbl.configure(foreground=idle_color)
        self.state_lbl.pack(side="left", padx=(0, 8))
        self.status_var = tk.StringVar(value="")
        ttk.Label(status_row, textvariable=self.status_var,
                  style="Hint.TLabel").pack(side="left")

        # ---- transcript (right column) ----
        # Stop Config Upload lives here (not the left column) so the left
        # column's height doesn't depend on it - keeps short sub-tabs
        # from needing to scroll on a smaller screen. Centered (not
        # right-anchored) so the buttons can't get pushed off-screen
        # when this column is narrow.
        trans_hdr = ttk.Frame(right)
        trans_hdr.pack(fill="x", padx=(8, 0), pady=(0, 4))
        ttk.Label(trans_hdr, text="Transcript",
                  style="Sec.TLabel").pack(anchor="center")
        btn_row = ttk.Frame(trans_hdr)
        btn_row.pack(anchor="center", pady=(4, 0))
        stop_col = ttk.Frame(btn_row)
        stop_col.pack(side="left")
        self.stop_btn = ttk.Button(stop_col, text="Stop Config Upload",
                                   command=self._stop, state="disabled")
        self.stop_btn.pack(anchor="center")
        ttk.Label(stop_col, text="(active only while running)",
                  style="Hint.TLabel").pack(anchor="center", pady=(2, 0))
        # anchor="n": stop_col is taller than this button alone (it has
        # the hint label below Stop Config Upload), and pack centers by
        # default - without this, Copy Transcript would sit lower than
        # Stop Config Upload instead of lining up with it.
        ttk.Button(btn_row, text="Copy Transcript",
                   command=self._copy_transcript).pack(
            side="left", padx=(8, 0), anchor="n")
        self.log = _scrolled_text(
            right, height=10, width=60, wrap="word",
            font=("Consolas", 9),
            bg=C["bg_input"], fg=C["fg"], insertbackground=C["fg"],
            selectbackground=C["sel_bg"], relief="flat", bd=2)
        self.log.pack(fill="both", expand=True, padx=(8, 0))
        self.log.configure(state="disabled")
        _attach_context_menu(self.log)

        # Progress bar for whatever's currently being pushed to the
        # device. Determinate with a real percentage where one exists
        # (firmware upload, byte-counted); indeterminate ("busy") for
        # everything else (console rule flows, deploy polling, etc.) -
        # there's no reliable way to know in advance how many prompts a
        # console flow still has left, so a bouncing bar is the honest
        # answer rather than a fabricated percentage.
        self.push_progress = ttk.Progressbar(
            right, orient="horizontal", mode="determinate", maximum=100)
        self.push_progress.pack(fill="x", padx=(8, 0), pady=(6, 0))

        self._refresh_ports()
        # Snap the divider once on first layout so the controls column
        # starts at its natural width and the transcript takes the rest;
        # after that the user owns the sash.
        self._sash_set = False
        body.bind("<Configure>", self._size_sash)

    def _size_sash(self, _event):
        if self._sash_set:
            return
        self.after_idle(self._apply_sash)

    def _apply_sash(self):
        if self._sash_set:
            return
        try:
            total = self._paned.winfo_width()
            if total <= 100:
                return
            # Controls' natural width plus the scrollbar; clamp so the
            # transcript always keeps at least ~240px.
            want = self._left_sf.inner.winfo_reqwidth() + 20
            pos = max(160, min(want, total - 240))
            self._paned.sashpos(0, pos)
            self._sash_set = True
        except Exception:
            pass

    def _resize_provision_nb(self, _evt=None):
        """Shrink the pre-stage/pre-ship sub-notebook to fit whichever tab
        is currently selected, instead of ttk's default of sizing to the
        tallest tab (see the comment where this is bound in _build_ui).
        """
        try:
            cur = self._provision_nb.select()
            if not cur:
                return
            tab = self._provision_nb.nametowidget(cur)
            tab.update_idletasks()
            self._provision_nb.configure(height=tab.winfo_reqheight())
        except tk.TclError:
            pass

    def _grid_field(self, parent, row, label, default="", show=None,
                    hint=""):
        ttk.Label(parent, text=label, width=22, anchor="w").grid(
            row=row, column=0, sticky="w", padx=4, pady=2)
        e = ttk.Entry(parent, width=30, show=show or "")
        if default:
            e.insert(0, default)
        e.grid(row=row, column=1, sticky="ew", padx=4, pady=2)
        _attach_context_menu(e)
        if hint:
            ttk.Label(parent, text=hint, style="Hint.TLabel").grid(
                row=row, column=2, sticky="w", padx=4)
        return e

    def _build_console_tab(self, nb):
        tab = ttk.Frame(nb, padding=(10, 8))
        nb.add(tab, text="1. Initial Console Config")

        self.user_e    = self._grid_field(tab, 0, "Username", "admin")
        self.cur_pw_e  = self._grid_field(tab, 1, "Current Password",
                                          "Admin123", show="*",
                                          hint="(factory default Admin123)")
        self.new_pw_e  = self._grid_field(tab, 2, "New Password", show="*")
        self.ip_e      = self._grid_field(tab, 3, "Management IP")
        self.mask_e    = self._grid_field(tab, 4, "Netmask",
                                          "255.255.255.0")
        self.gw_e      = self._grid_field(tab, 5, "Gateway",
                                          hint="(Gateway IP)")
        self.host_e    = self._grid_field(tab, 6, "Hostname",
                                          hint="(blank = keep default)")
        self.dns_e     = self._grid_field(tab, 7, "DNS Servers",
                                          hint="(blank = keep default)")
        self.domain_e  = self._grid_field(tab, 8, "Search Domain",
                                          hint="(blank = none)")
        tab.columnconfigure(1, weight=1)

        bf = ttk.Frame(tab)
        bf.grid(row=9, column=0, columnspan=3, sticky="w",
                padx=4, pady=(8, 2))
        self.setup_btn = ttk.Button(bf, text="Run Initial Setup",
                                    command=self._start_initial_setup)
        self.setup_btn.pack(side="left")
        self.change_ip_btn = ttk.Button(
            bf, text="Change Management IP...",
            command=self._start_change_ip)
        self.change_ip_btn.pack(side="left", padx=8)
        self.erase_btn = ttk.Button(bf, text="Erase Configuration...",
                                    command=self._start_erase)
        self.erase_btn.pack(side="left")
        ttk.Label(tab,
                  text="Change Management IP = fix a wrong IP/mask/"
                       "gateway on an already-provisioned device without "
                       "erasing it (the day-0 wizard only runs once, so "
                       "re-running Initial Setup won't apply a new IP). "
                       "Erase = recovery for login-loop / 'FTD service "
                       "not installed' (paperclip-reset first, then run).",
                  style="Hint.TLabel", wraplength=560,
                  justify="left").grid(
            row=10, column=0, columnspan=3, sticky="w", padx=4)

    def _build_fdm_tab(self, nb):
        tab = ttk.Frame(nb, padding=(10, 8))
        nb.add(tab, text="2. Initial FDM Config")

        self.fdm_ip_e   = self._grid_field(tab, 0, "Device IP",
                                           hint="(management IP from "
                                                "step 1)")
        self.fdm_user_e = self._grid_field(tab, 1, "Username", "admin")
        self.fdm_pw_e   = self._grid_field(tab, 2, "Password", show="*",
                                           hint="(password set in step 1)")

        ttk.Label(tab, text="Firmware Image", width=22, anchor="w").grid(
            row=3, column=0, sticky="w", padx=4, pady=2)
        self.fw_e = ttk.Entry(tab, width=30)
        self.fw_e.grid(row=3, column=1, sticky="ew", padx=4, pady=2)
        _attach_context_menu(self.fw_e)
        ttk.Button(tab, text="Browse...",
                   command=self._browse_firmware).grid(
            row=3, column=2, padx=4, pady=2, sticky="w")
        tab.columnconfigure(1, weight=1)

        bf = ttk.Frame(tab)
        bf.grid(row=4, column=0, columnspan=3, sticky="w",
                padx=4, pady=(8, 2))
        self.act_eula_var   = tk.IntVar(value=1)
        self.act_eval_var   = tk.IntVar(value=1)
        self.act_deploy_var = tk.IntVar(value=1)
        self._actions_popup = None
        # A real Menubutton (not a plain Button) so its dropdown arrow
        # matches Fix Web Cert's pixel-for-pixel - but no menu is ever
        # assigned; the click is intercepted below and "break" stops it
        # from posting a native tk.Menu, whose checkbuttons close the
        # menu on every click (bad for ticking multiple boxes). Our own
        # popup opens instead and stays open until you click elsewhere
        # or the Actions button again.
        self.actions_mb = ttk.Menubutton(bf, text="Actions")
        self.actions_mb.bind("<Button-1>", self._on_actions_button_click)
        self.actions_mb.pack(side="left")
        self.actions_run_btn = ttk.Button(
            bf, text="RUN", style="Run.TButton", width=6,
            command=self._on_run_stop_click)
        self.actions_run_btn.pack(side="left", padx=(4, 0))
        self.webcert_btn = ttk.Menubutton(bf, text="Fix Web Cert (Expired)")
        webcert_menu = tk.Menu(self.webcert_btn, tearoff=False,
                               bg=C["bg2"], fg=C["fg"],
                               activebackground=C["border"],
                               activeforeground=C["fg"])
        webcert_menu.add_command(
            label="Create Local Cert",
            command=lambda: self._start_fdm("webcert"))
        webcert_menu.add_command(
            label="Add Third-Party Cert...",
            command=self._open_third_party_cert_dialog)
        self.webcert_btn["menu"] = webcert_menu
        self.webcert_btn.pack(side="left", padx=(8, 0))
        self.upgrade_btn = ttk.Button(
            bf, text="Upload Firmware & Upgrade",
            command=lambda: self._start_fdm("upgrade"))
        self.upgrade_btn.pack(side="left", padx=8)

        ttk.Label(tab,
                  text="FDM takes ~10 minutes to come up after the "
                       "console setup finishes; these actions wait and "
                       "retry for up to 10 minutes, so it is safe to "
                       "click right away. Actions opens a checklist that "
                       "stays open while you tick Accept EULA / Check "
                       "the 90-Day Eval / Run Initial Deployment as "
                       "needed (each is safe to repeat if already done) "
                       "- click Actions again or click elsewhere to "
                       "close it, then click RUN. RUN turns into a "
                       "red STOP button while it's running - same as "
                       "Stop Config Upload. The upgrade "
                       "installs and reboots on its own (~45 minutes); "
                       "the API drops mid-upgrade, which is normal. Fix "
                       "Web Cert is the recovery for an upgrade that "
                       "fails with "
                       "'certificate has already expired' (out-of-box "
                       "7.0.1): 'Create Local Cert' generates a fresh "
                       "self-signed web certificate, assigns it, and "
                       "deploys - then run the upgrade again. "
                       "'Add Third-Party Cert' uploads a CA-issued "
                       "certificate and key instead.",
                  style="Hint.TLabel", wraplength=560,
                  justify="left").grid(
            row=5, column=0, columnspan=3, sticky="w", padx=4)

    def _build_preship_tab(self, nb):
        tab = ttk.Frame(nb, padding=(10, 8))
        nb.add(tab, text="3. Location Config")

        self.ps_pw_e  = self._grid_field(tab, 0, "Admin Password",
                                         show="*",
                                         hint="(set during pre-stage)")
        self.ps_fmc_e = self._grid_field(tab, 1, "FMC IP")
        self.ps_key_e = self._grid_field(tab, 2, "Registration Key")

        self.ps_data_var = tk.IntVar(value=1)
        ttk.Checkbutton(tab,
                        text="Configure data interface as management "
                             "(uncheck for HA)",
                        variable=self.ps_data_var).grid(
            row=3, column=0, columnspan=3, sticky="w", padx=4,
            pady=(6, 2))
        self.ps_iface_e = self._grid_field(tab, 4, "Data Interface",
                                           "Ethernet1/1")
        self.ps_name_e  = self._grid_field(tab, 5, "Interface Name")
        self.ps_ip_e    = self._grid_field(tab, 6, "IP Address")
        self.ps_mask_e  = self._grid_field(tab, 7, "Netmask",
                                           "255.255.255.252",
                                           hint="(/30)")
        self.ps_gw_e    = self._grid_field(tab, 8, "Gateway")
        self.ps_dns_e   = self._grid_field(tab, 9, "DNS Servers",
                                           "0.0.0.0")
        self.ps_ddns_e  = self._grid_field(tab, 10, "DDNS Update URL",
                                           "none")

        self.ps_disable_var = tk.IntVar(value=0)
        ttk.Checkbutton(tab,
                        text="Disable management0 (do NOT use for HA)",
                        variable=self.ps_disable_var).grid(
            row=11, column=0, columnspan=3, sticky="w", padx=4,
            pady=(6, 2))
        self.ps_dedic_var = tk.IntVar(value=0)
        ttk.Checkbutton(tab,
                        text="Configure dedicated management0 "
                             "(2100/3100 series)",
                        variable=self.ps_dedic_var).grid(
            row=12, column=0, columnspan=3, sticky="w", padx=4)
        self.ps_mgmt_e = self._grid_field(tab, 13,
                                          "Mgmt0 IP / Mask / GW",
                                          hint="(space-separated)")

        ttk.Label(tab, text="Site Name", width=22, anchor="w").grid(
            row=14, column=0, sticky="w", padx=4, pady=2)
        self.ps_site_e = ttk.Entry(tab, width=30)
        self.ps_site_e.grid(row=14, column=1, sticky="ew",
                            padx=4, pady=2)
        _attach_context_menu(self.ps_site_e)
        rackf = ttk.Frame(tab)
        rackf.grid(row=14, column=2, sticky="w", padx=4)
        ttk.Label(rackf, text="S Rack #").pack(side="left")
        self.ps_rack_e = ttk.Entry(rackf, width=10)
        self.ps_rack_e.pack(side="left", padx=(6, 0))
        _attach_context_menu(self.ps_rack_e)
        tab.columnconfigure(1, weight=1)

        self.ps_capture_var = tk.IntVar(value=1)
        ttk.Checkbutton(tab,
                        text="Capture device config when finished "
                             "(named date + site + rack)",
                        variable=self.ps_capture_var).grid(
            row=15, column=0, columnspan=3, sticky="w", padx=4,
            pady=(6, 2))

        bf = ttk.Frame(tab)
        bf.grid(row=16, column=0, columnspan=3, sticky="w",
                padx=4, pady=(8, 2))
        self.preship_btn = ttk.Button(bf, text="Upload Config",
                                      command=self._start_preship)
        self.preship_btn.pack(side="left")
        self.capture_btn = ttk.Button(
            bf, text="Capture Config Only",
            command=lambda: self._start_preship(capture_only=True))
        self.capture_btn.pack(side="left", padx=8)
        ttk.Label(tab,
                  text="Runs over the console: configure manager add, "
                       "then the management-data-interface wizard and "
                       "any management0 steps, then captures show "
                       "managers / network / routes / version.",
                  style="Hint.TLabel", wraplength=560,
                  justify="left").grid(
            row=17, column=0, columnspan=3, sticky="w", padx=4)

    # --------------------------------------------------------- profiles
    def _build_profile_bar(self, parent, before=None):
        # pack(before=None) is an error, so only pass it when anchored.
        anchor = {"before": before} if before is not None else {}
        pf = ttk.Frame(parent)
        pf.pack(fill="x", pady=(0, 6), **anchor)
        ttk.Label(pf, text="Profile", width=22, anchor="w").grid(
            row=0, column=0, sticky="w", padx=4, pady=2)
        self.profile_cb = ttk.Combobox(pf, width=28)
        self.profile_cb.grid(row=0, column=1, sticky="ew", padx=4, pady=2)
        self.profile_cb.bind("<<ComboboxSelected>>", self._load_profile)
        _attach_context_menu(self.profile_cb)
        ttk.Button(pf, text="Save", command=self._save_profile).grid(
            row=0, column=2, padx=4, pady=2, sticky="w")
        ttk.Button(pf, text="Delete", style="Del.TButton",
                   command=self._delete_profile).grid(
            row=0, column=3, padx=4, pady=2, sticky="w")
        pf.columnconfigure(1, weight=1)
        ttk.Label(parent,
                  text="Save the fields above (IPs, masks, passwords, "
                       "interfaces) under a name to reuse them. Type a "
                       "name and click Save; pick one to load it.",
                  style="Hint.TLabel", wraplength=560,
                  justify="left").pack(anchor="w", pady=(0, 4), **anchor)
        self._refresh_profiles()

    def _profile_fields(self):
        """Form fields persisted in a profile, keyed by stable names.

        Returns (text-entry widgets, checkbox IntVars). The site name and
        S rack number are per-device labels for the capture file, not
        reusable settings, so they are deliberately left out.
        """
        entries = {
            "username":          self.user_e,
            "current_password":  self.cur_pw_e,
            "new_password":      self.new_pw_e,
            "ip":                self.ip_e,
            "netmask":           self.mask_e,
            "gateway":           self.gw_e,
            "hostname":          self.host_e,
            "dns":               self.dns_e,
            "search_domain":     self.domain_e,
            "fdm_ip":            self.fdm_ip_e,
            "fdm_username":      self.fdm_user_e,
            "fdm_password":      self.fdm_pw_e,
            "firmware":          self.fw_e,
            "ps_admin_password": self.ps_pw_e,
            "ps_fmc_ip":         self.ps_fmc_e,
            "ps_reg_key":        self.ps_key_e,
            "ps_data_iface":     self.ps_iface_e,
            "ps_iface_name":     self.ps_name_e,
            "ps_ip":             self.ps_ip_e,
            "ps_netmask":        self.ps_mask_e,
            "ps_gateway":        self.ps_gw_e,
            "ps_dns":            self.ps_dns_e,
            "ps_ddns":           self.ps_ddns_e,
            "ps_mgmt":           self.ps_mgmt_e,
        }
        checks = {
            "ps_use_data_mgmt":  self.ps_data_var,
            "ps_disable_mgmt":   self.ps_disable_var,
            "ps_dedicated_mgmt": self.ps_dedic_var,
            "ps_capture":        self.ps_capture_var,
        }
        return entries, checks

    def _collect_profile(self):
        entries, checks = self._profile_fields()
        data: dict[str, Any] = {k: w.get() for k, w in entries.items()}
        data.update({k: int(v.get()) for k, v in checks.items()})
        return data

    def _apply_profile(self, data):
        entries, checks = self._profile_fields()
        for key, widget in entries.items():
            if key in data:
                widget.delete(0, "end")
                widget.insert(0, str(data[key] or ""))
        for key, var in checks.items():
            if key in data:
                try:
                    var.set(int(data[key]))
                except (TypeError, ValueError):
                    pass

    def _refresh_profiles(self, select=None):
        self.profile_cb["values"] = sorted(self._profiles)
        if select is not None:
            self.profile_cb.set(select)

    def _load_profile(self, _evt=None):
        name = self.profile_cb.get().strip()
        data = self._profiles.get(name)
        if not data:
            return
        self._apply_profile(data)
        self._set_status(f"Loaded profile '{name}'")

    def _save_profile(self):
        name = self.profile_cb.get().strip()
        if not name:
            _dialog("Name Required",
                    "Type a profile name in the box, then click Save.",
                    "warning")
            return
        if name in self._profiles and not _ask(
                "Overwrite Profile",
                f"A profile named '{name}' already exists. "
                "Overwrite it?"):
            return
        data = self._collect_profile()
        # Soft format check - a profile may be saved partially filled, so
        # flag bad-looking addresses but let the user save anyway.
        fmt = field_errors([
            ("Management IP",  data.get("ip"),         "ip"),
            ("Netmask",        data.get("netmask"),    "mask"),
            ("Gateway",        data.get("gateway"),    "ip"),
            ("FDM device IP",  data.get("fdm_ip"),     "ip"),
            ("DNS Servers",    data.get("dns"),        "ip_csv"),
            ("FMC IP",         data.get("ps_fmc_ip"),  "ip"),
            ("Pre-ship IP",    data.get("ps_ip"),      "ip"),
            ("Pre-ship mask",  data.get("ps_netmask"), "mask"),
            ("Pre-ship gateway", data.get("ps_gateway"), "ip"),
            ("Pre-ship DNS",   data.get("ps_dns"),     "ip_csv"),
        ])
        if fmt and not _ask(
                "Invalid Values",
                "- " + "\n- ".join(fmt) + "\n\nSave the profile anyway?"):
            return
        self._profiles[name] = data
        save_json("ftd_profiles.json", self._profiles)
        self._refresh_profiles(select=name)
        self._set_status(f"Saved profile '{name}'")

    def _delete_profile(self):
        name = self.profile_cb.get().strip()
        if name not in self._profiles:
            _dialog("No Such Profile",
                    "Select a saved profile to delete.", "warning")
            return
        if not _ask("Delete Profile", f"Delete the profile '{name}'?"):
            return
        self._profiles.pop(name, None)
        save_json("ftd_profiles.json", self._profiles)
        self._refresh_profiles(select="")
        self._set_status(f"Deleted profile '{name}'")

    def _refresh_ports(self):
        refresh_com_ports(self.port_cb)

    def _browse_firmware(self):
        path = filedialog.askopenfilename(
            parent=self.dlg, title="Select FTD upgrade image",
            filetypes=[("FTD upgrade image", "*.sh *.REL.tar *.tar"),
                       ("All files", "*.*")])
        if path:
            self.fw_e.delete(0, "end")
            self.fw_e.insert(0, path)

    # ---------------------------------------------------------- logging
    def _log(self, msg, final=False):
        """Scrub secrets and marshal transcript text to the UI thread.

        A device may echo a password back split across read chunks, so
        the last ``_holdback`` characters are carried over and re-checked
        against the next message instead of being displayed immediately;
        ``final=True`` flushes the carry at the end of an operation.
        Secrets and holdback are captured on the main thread in _begin -
        tk widgets must not be read from the worker.
        """
        if self._closing:
            return
        text = self._carry + msg
        for pw in self._active_secrets:
            if pw and pw in text:
                text = text.replace(pw, "********")
        if final or not self._holdback:
            self._carry, out = "", text
        elif len(text) <= self._holdback:
            self._carry, out = text, ""
        else:
            self._carry = text[-self._holdback:]
            out = text[:-self._holdback]
        if out:
            try:
                self.dlg.after(0, self._log_main, out)
            except Exception:
                pass  # dialog was destroyed mid-operation

    def _log_main(self, msg):
        if self._closing:
            return
        try:
            # Follow the output only when already at the bottom, so
            # scrolling back through the transcript isn't yanked down
            # by every new chunk.
            follow = self.log.yview()[1] >= 0.999
            self.log.configure(state="normal")
            self.log.insert("end", msg)
            if follow:
                self.log.see("end")
            self.log.configure(state="disabled")
        except tk.TclError:
            pass

    def _copy_transcript(self):
        txt = self.log.get("1.0", "end").strip()
        if not txt:
            _dialog("Empty", "The transcript is empty.", "warning")
            return
        self.clipboard_clear()
        self.clipboard_append(txt)
        _dialog("Copied", "Transcript copied to clipboard.")

    def _set_status(self, text):
        if self._closing:
            return
        try:
            self.dlg.after(0, self.status_var.set, text)
        except Exception:
            pass

    def _set_state(self, state):
        """Set the traffic-light indicator (idle / starting / running).

        Safe to call from a worker thread - the actual widget update is
        marshalled onto the UI thread.
        """
        info = self._STATE_INFO.get(state, self._STATE_INFO["idle"])
        try:
            self.dlg.after(0, self._apply_state, info)
        except Exception:
            pass

    def _apply_state(self, info):
        if self._closing:
            return
        color, word = info
        try:
            self.status_light.itemconfigure(self._light_dot, fill=color)
            self.state_lbl.configure(foreground=color)
            self.state_var.set(word)
        except tk.TclError:
            pass

    # ---------------------------------------------------------- control
    def _begin(self, target, args):
        if self._busy:
            _dialog("Busy", "Another operation is still running.",
                    "warning")
            return
        self._busy      = True
        self._stop_flag = False
        self._active_secrets = [pw for pw in (self.cur_pw_e.get(),
                                              self.new_pw_e.get(),
                                              self.fdm_pw_e.get(),
                                              self.ps_pw_e.get()) if pw]
        self._holdback = max(
            (len(pw) for pw in self._active_secrets), default=1) - 1
        self._carry = ""
        self._set_state("starting")
        self.stop_btn.configure(state="normal")
        for b in self._action_btns:
            b.configure(state="disabled")
        self._set_run_stop_appearance(running=True)
        # Default to a "something's happening" animation; operations
        # that know a real percentage (e.g. firmware upload) switch it
        # to determinate themselves via _set_progress_determinate.
        self._set_progress_indeterminate()
        self._worker = threading.Thread(target=target, args=args,
                                        daemon=True)
        self._worker.start()

    def _finish(self):
        self._log("", final=True)   # flush the scrub carry
        self._busy = False
        self._set_state("idle")
        try:
            self.dlg.after(0, self._reset_buttons)
        except Exception:
            pass

    def _reset_buttons(self):
        if self._closing:
            return
        try:
            self.stop_btn.configure(state="disabled")
            for b in self._action_btns:
                b.configure(state="normal")
            self._set_run_stop_appearance(running=False)
            self._reset_progress()
        except tk.TclError:
            pass

    def _set_progress_indeterminate(self):
        try:
            if str(self.push_progress["mode"]) != "indeterminate":
                self.push_progress.configure(mode="indeterminate")
                self.push_progress.start(12)
        except tk.TclError:
            pass

    def _set_progress_determinate(self, current, total):
        """Switch to (or update) a real percentage - called from a
        worker thread, so always go through this rather than touching
        the widget directly."""
        try:
            if str(self.push_progress["mode"]) != "determinate":
                self.push_progress.stop()
                self.push_progress.configure(mode="determinate")
            self.push_progress["value"] = 0 if not total else (
                current / total) * 100
        except tk.TclError:
            pass

    def _reset_progress(self):
        try:
            self.push_progress.stop()
            self.push_progress.configure(mode="determinate")
            self.push_progress["value"] = 0
        except tk.TclError:
            pass

    def _set_run_stop_appearance(self, running):
        """Flip the Actions RUN/STOP toggle - tied to the same busy
        state as Stop Config Upload, just with its own look: green
        "RUN" (click to start the checked Actions) while idle, red
        "STOP" (click to stop whatever's running - not just Actions)
        while busy."""
        try:
            if running:
                self.actions_run_btn.configure(text="STOP",
                                              style="Del.TButton")
            else:
                self.actions_run_btn.configure(text="RUN",
                                              style="Run.TButton")
        except tk.TclError:
            pass

    def _on_run_stop_click(self):
        if self._busy:
            self._stop()
        else:
            self._start_actions()

    def _stop(self):
        self._stop_flag = True
        self._set_status("Stopping...")

    @staticmethod
    def _clear_stale_line(ser):
        """Send Ctrl-C so a command left sitting unsubmitted on the
        device's CLI line (see Rule's crlf option) doesn't linger past
        this session closing. Without this, a syntax error or a stop
        mid-command can leave a stale, half-typed line waiting at the
        prompt - the next reconnect (this app or someone at a real
        terminal) then either types onto the end of it or has it
        silently rejected. Best-effort: the port may already be in a
        bad state by the time we're closing it.
        """
        try:
            ser.write(b"\x03")
        except Exception:
            pass

    def _on_destroy(self, event):
        # <Destroy> bubbles up from child widgets; act only on the tab
        # itself (fires when the notebook is rebuilt on import/theme
        # change, or on app exit).
        if event.widget is not self:
            return
        self._closing  = True
        self._stop_flag = True
        self._close_actions_menu()
        # Closing the port unblocks a worker stuck in a serial read/write;
        # the _closing flag silences its callbacks. No blocking join - the
        # worker is a daemon thread, so it dies with the process.
        ser = self._ser
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    # ----------------------------------------------------- console flow
    def _console_answers(self):
        return {
            "username":         self.user_e.get().strip() or "admin",
            "current_password": self.cur_pw_e.get(),
            "new_password":     self.new_pw_e.get(),
            "ip":               self.ip_e.get().strip(),
            "netmask":          self.mask_e.get().strip(),
            "gateway":          self.gw_e.get().strip(),
            "hostname":         self.host_e.get().strip(),
            "dns":              self.dns_e.get().strip(),
            "search_domain":    self.domain_e.get().strip(),
        }

    @staticmethod
    def _non_ascii_fields(answers):
        """Console answers are sent as ASCII; find any that can't be.

        Without this check a password like 'Pässw0rd!' would be silently
        sent to the device as 'P?ssw0rd!' - accepted (confirm gets the
        same mangling) but different from what the user typed.
        """
        return [key for key, val in answers.items()
                if isinstance(val, str)
                and any(ord(ch) > 127 for ch in val)]

    def _selected_port(self):
        sel = self.port_cb.get().strip()
        if not sel:
            _dialog("No COM port", "Select a COM port first.", "warning")
            return None
        return sel.split(" ", 1)[0]

    def _baud(self):
        try:
            return int(self.baud_cb.get())
        except ValueError:
            return 9600

    def _start_initial_setup(self):
        port = self._selected_port()
        if port is None:
            return
        a = self._console_answers()
        missing = [k for k in ("new_password", "ip", "netmask", "gateway")
                   if not a[k]]
        if missing:
            _dialog("Missing Fields",
                    "Fill in: " + ", ".join(
                        m.replace("_", " ") for m in missing),
                    "warning")
            return
        bad = self._non_ascii_fields(a)
        if bad:
            _dialog("Non-ASCII Characters",
                    "The console only accepts ASCII. Fix: " + ", ".join(
                        b.replace("_", " ") for b in bad),
                    "warning")
            return
        fmt = field_errors([
            ("Management IP", a["ip"],      "ip"),
            ("Netmask",       a["netmask"], "mask"),
            ("Gateway",       a["gateway"], "ip"),
            ("DNS Servers",   a["dns"],     "ip_csv"),
        ])
        if fmt:
            _dialog("Invalid Values", "- " + "\n- ".join(fmt), "warning")
            return
        sn_err = subnet_error("Management network", a["ip"], a["netmask"],
                              a["gateway"])
        if sn_err:
            _dialog("Invalid Values", "- " + sn_err, "warning")
            return
        rules = initial_setup_rules(a)
        # Pre-fill the FDM tab so step 2 is one click away.
        self.fdm_ip_e.delete(0, "end")
        self.fdm_ip_e.insert(0, a["ip"])
        self.fdm_pw_e.delete(0, "end")
        self.fdm_pw_e.insert(0, a["new_password"])
        self._begin(self._run_console,
                    (port, self._baud(), rules, "Initial setup",
                     SETUP_TIMEOUT, SETUP_IDLE_TIMEOUT))

    def _start_change_ip(self):
        """Fix a wrong management IP/mask/gateway on a device that has
        already completed the day-0 wizard - see change_mgmt_ip_rules()
        for why re-running Initial Setup can't do this."""
        port = self._selected_port()
        if port is None:
            return
        a = self._console_answers()
        missing = [k for k in ("current_password", "ip", "netmask",
                               "gateway") if not a[k]]
        if missing:
            _dialog("Missing Fields",
                    "Fill in: " + ", ".join(
                        m.replace("_", " ") for m in missing),
                    "warning")
            return
        bad = self._non_ascii_fields(a)
        if bad:
            _dialog("Non-ASCII Characters",
                    "The console only accepts ASCII. Fix: " + ", ".join(
                        b.replace("_", " ") for b in bad),
                    "warning")
            return
        fmt = field_errors([
            ("Management IP", a["ip"],      "ip"),
            ("Netmask",       a["netmask"], "mask"),
            ("Gateway",       a["gateway"], "ip"),
        ])
        if fmt:
            _dialog("Invalid Values", "- " + "\n- ".join(fmt), "warning")
            return
        sn_err = subnet_error("Management network", a["ip"], a["netmask"],
                              a["gateway"])
        if sn_err:
            _dialog("Invalid Values", "- " + sn_err, "warning")
            return
        rules = change_mgmt_ip_rules(a)
        # Keep the FDM tab's device IP in sync with the corrected address.
        self.fdm_ip_e.delete(0, "end")
        self.fdm_ip_e.insert(0, a["ip"])
        self._begin(self._run_console,
                    (port, self._baud(), rules, "Change management IP",
                     CHANGE_IP_TIMEOUT, CHANGE_IP_IDLE_TIMEOUT))

    def _start_erase(self):
        port = self._selected_port()
        if port is None:
            return
        if not _ask("Erase Configuration",
                    "This wipes the FTD back to factory defaults and "
                    "reboots it. Continue?"):
            return
        a = self._console_answers()
        if not a["new_password"]:
            # The forced password change may not trigger; reuse current.
            a["new_password"] = a["current_password"]
        bad = self._non_ascii_fields(a)
        if bad:
            _dialog("Non-ASCII Characters",
                    "The console only accepts ASCII. Fix: " + ", ".join(
                        b.replace("_", " ") for b in bad),
                    "warning")
            return
        rules = erase_config_rules(a)
        self._begin(self._run_console,
                    (port, self._baud(), rules, "Erase configuration",
                     ERASE_TIMEOUT, 300.0))

    def _scanning_log(self, scanner):
        """A log callback that feeds the error scanner, then logs as usual."""
        def _log(msg):
            scanner.feed(msg)
            self._log(msg)
        return _log

    def _report_console_errors(self, scanner):
        """Append a consolidated error summary if the console flagged any."""
        if scanner.errors:
            self._log("\n" + scanner.summary() + "\n")

    def _session_probe_note(self, rule_name):
        """Log whether the console needed a fresh login or was already
        sitting at an open, logged-in session (see ExpectSession's
        on_first_fire - called once, with the very first rule to fire).
        """
        if rule_name in LOGIN_RULE_NAMES:
            self._log("[netforge: no active session found - logging "
                      "in]\n")
        else:
            self._log("[netforge: existing session detected - "
                      "skipping login]\n")

    def _notify_complete(self, label):
        """Pop up a small confirmation for operations that don't already
        end in a save-file dialog (the pre-ship capture flow's save
        prompt already serves as that confirmation)."""
        try:
            self.dlg.after(0, self._show_complete_dialog, label)
        except Exception:
            pass  # dialog was destroyed mid-operation

    def _show_complete_dialog(self, label):
        if self._closing:
            return
        # str.title() mangles all-caps acronyms ("IP" -> "Ip"); fix those
        # back up rather than avoiding title() and losing "Initial Setup"
        # / "Erase Configuration" style casing for the common case.
        title = re.sub(r"\bIp\b", "IP", label.title())
        _dialog(f"{title} Complete", f"{label} finished successfully.")

    _OPEN_TIMEOUT = 8.0

    def _open_port_cancellable(self, port, baud):
        """Open *port*, but never leave the worker stuck past ~8 seconds.

        A wrong COM port (a virtual/Bluetooth port, or one claimed by
        another driver) can hang inside pyserial's open() call itself -
        before any read/write happens, so the normal stop-flag check in
        the console loop never gets a chance to run and "Stop Config
        Upload" does nothing. Racing the open in its own daemon thread
        means a bad port choice costs a few seconds instead of forcing a
        full app restart; also polls the stop flag so clicking Stop
        while "Opening..." is shown returns immediately. If the open
        thread eventually succeeds after we give up on it, the orphaned
        handle is simply left for the OS/GC - it's never read from or
        used.

        Returns (serial_object_or_None, error_message_or_None).
        """
        box = {}

        def _open():
            try:
                box["ser"] = open_console_port(port, baud)
            except Exception as exc:
                box["exc"] = exc

        t = threading.Thread(target=_open, daemon=True)
        t.start()
        deadline = time.monotonic() + self._OPEN_TIMEOUT
        while t.is_alive() and time.monotonic() < deadline:
            if self._stop_flag:
                return None, "stopped by user"
            t.join(0.1)
        if t.is_alive():
            return None, (f"timed out opening {port} - it may be the "
                          "wrong port, or a device that isn't "
                          "responding")
        if "exc" in box:
            return None, str(box["exc"])
        return box.get("ser"), None

    def _run_console(self, port, baud, rules, label, timeout,
                     idle_timeout):
        try:
            self._set_status(f"Opening {port} @ {baud}...")
            self._log(f"--- {label}: opening {port} at {baud} baud ---\n")
            ser, err = self._open_port_cancellable(port, baud)
            if err:
                self._log(f"\n--- {label}: could not open {port}: "
                          f"{err} ---\n")
                self._set_status(f"{label} stopped: {err}")
                return
            self._ser = ser
            self._set_state("running")
            self._set_status(f"{label} running... watch the transcript")
            scanner = LineErrorScanner()
            session = ExpectSession(
                self._ser, rules, log=self._scanning_log(scanner),
                stop=lambda: self._stop_flag,
                overall_timeout=timeout,
                idle_timeout=idle_timeout,
                on_first_fire=self._session_probe_note,
                settle=1.5)
            result = session.run()
            scanner.flush()
            if result.ok:
                self._log(f"\n--- {label} finished ({result.reason}) ---\n")
                self._set_status(f"{label} complete")
                self._notify_complete(label)
            else:
                self._log(f"\n--- {label} did not finish: "
                          f"{result.reason} ---\n"
                          f"Steps completed: "
                          f"{', '.join(result.fired) or '(none)'}\n")
                self._set_status(f"{label} stopped: {result.reason}")
            self._report_console_errors(scanner)
        except Exception as exc:
            self._log(f"\nERROR: {exc}\n")
            self._set_status("Error - see transcript")
        finally:
            ser, self._ser = self._ser, None
            if ser is not None:
                if self._stop_flag:
                    self._clear_stale_line(ser)
                try:
                    ser.close()
                except Exception:
                    pass
            self._finish()

    # ---------------------------------------------------- pre-ship flow
    def _preship_answers(self):
        pw   = self.ps_pw_e.get()
        mgmt = self.ps_mgmt_e.get().split()
        return {
            "username":         "admin",
            "current_password": pw,
            # No forced password change is expected at pre-ship; if one
            # appears anyway, keep the same password.
            "new_password":     pw,
            "fmc_ip":           self.ps_fmc_e.get().strip(),
            "reg_key":          self.ps_key_e.get().strip(),
            "use_data_mgmt":    bool(self.ps_data_var.get()),
            "data_iface":       self.ps_iface_e.get().strip()
                                or "Ethernet1/1",
            "iface_name":       self.ps_name_e.get().strip(),
            "ip":               self.ps_ip_e.get().strip(),
            "netmask":          self.ps_mask_e.get().strip()
                                or "255.255.255.252",
            "gateway":          self.ps_gw_e.get().strip(),
            "dns":              self.ps_dns_e.get().strip() or "0.0.0.0",
            "ddns":             self.ps_ddns_e.get().strip() or "none",
            "disable_mgmt":     bool(self.ps_disable_var.get()),
            "dedicated_mgmt":   bool(self.ps_dedic_var.get()),
            "mgmt_ip":          mgmt[0] if len(mgmt) > 0 else "",
            "mgmt_netmask":     mgmt[1] if len(mgmt) > 1 else "",
            "mgmt_gateway":     mgmt[2] if len(mgmt) > 2 else "",
        }

    def _capture_filename(self):
        parts = [datetime.now().strftime("%Y-%m-%d"),
                 self.ps_site_e.get().strip(),
                 self.ps_rack_e.get().strip()]
        name = " ".join(p for p in parts if p)
        return re.sub(r'[\\/:*?"<>|]', "_", name) + ".txt"

    def _start_preship(self, capture_only=False):
        port = self._selected_port()
        if port is None:
            return
        a = self._preship_answers()
        missing = []
        if not a["current_password"]:
            missing.append("admin password")
        if not capture_only:
            if not a["fmc_ip"]:
                missing.append("FMC IP")
            if not a["reg_key"]:
                missing.append("registration key")
            if a["use_data_mgmt"]:
                missing += [lbl for lbl, key in
                            (("interface name", "iface_name"),
                             ("IP address", "ip"),
                             ("gateway", "gateway"))
                            if not a[key]]
            if a["dedicated_mgmt"] and not (a["mgmt_ip"]
                                            and a["mgmt_netmask"]
                                            and a["mgmt_gateway"]):
                missing.append("mgmt0 IP / mask / gateway")
        if missing:
            _dialog("Missing Fields",
                    "Fill in: " + ", ".join(missing), "warning")
            return
        bad = self._non_ascii_fields(a)
        if bad:
            _dialog("Non-ASCII Characters",
                    "The console only accepts ASCII. Fix: " + ", ".join(
                        b.replace("_", " ") for b in bad),
                    "warning")
            return
        if not capture_only:
            specs = [
                ("FMC IP",            a["fmc_ip"],  "ip"),
                ("Registration Key",  a["reg_key"], "alnum"),
                ("Data interface IP", a["ip"],      "ip"),
                ("Netmask",           a["netmask"], "mask"),
                ("Gateway",           a["gateway"], "ip"),
                ("DNS Servers",       a["dns"],     "ip_csv"),
            ]
            if a["dedicated_mgmt"]:
                specs += [
                    ("Mgmt0 IP",      a["mgmt_ip"],      "ip"),
                    ("Mgmt0 mask",    a["mgmt_netmask"], "mask"),
                    ("Mgmt0 gateway", a["mgmt_gateway"], "ip"),
                ]
            fmt = field_errors(specs)
            if fmt:
                _dialog("Invalid Values", "- " + "\n- ".join(fmt),
                        "warning")
                return
            sn_errs = []
            if a["use_data_mgmt"]:
                e = subnet_error("Data interface", a["ip"], a["netmask"],
                                 a["gateway"])
                if e:
                    sn_errs.append(e)
            if a["dedicated_mgmt"]:
                e = subnet_error("Mgmt0", a["mgmt_ip"], a["mgmt_netmask"],
                                 a["mgmt_gateway"])
                if e:
                    sn_errs.append(e)
            if sn_errs:
                _dialog("Invalid Values", "- " + "\n- ".join(sn_errs),
                        "warning")
                return
        if capture_only:
            rules, label = capture_login_rules(a), "Pre-ship capture"
        else:
            rules, label = (preship_rules(a, confirm=self._confirm_overwrite),
                            "Pre-ship config")
        do_capture = capture_only or bool(self.ps_capture_var.get())
        self._begin(self._run_preship,
                    (port, self._baud(), rules, label, do_capture,
                     self._capture_filename()))

    def _run_preship(self, port, baud, rules, label, do_capture, fname):
        try:
            self._set_status(f"Opening {port} @ {baud}...")
            self._log(f"--- {label}: opening {port} at {baud} baud ---\n")
            ser, err = self._open_port_cancellable(port, baud)
            if err:
                self._log(f"\n--- {label}: could not open {port}: "
                          f"{err} ---\n")
                self._set_status(f"{label} stopped: {err}")
                return
            self._ser = ser
            self._set_state("running")
            self._set_status(f"{label} running... watch the transcript")
            scanner = LineErrorScanner()
            session = ExpectSession(
                self._ser, rules, log=self._scanning_log(scanner),
                stop=lambda: self._stop_flag,
                overall_timeout=PRESHIP_TIMEOUT,
                idle_timeout=PRESHIP_IDLE_TIMEOUT,
                on_first_fire=self._session_probe_note,
                settle=1.5)
            result = session.run()
            scanner.flush()
            if not result.ok:
                if result.reason == "mdi-conflict":
                    self._log(f"\n--- {label} cancelled: the data "
                              f"interface was already configured and "
                              f"you chose not to overwrite it ---\n")
                    self._set_status(f"{label} cancelled - not overwritten")
                    return
                self._log(f"\n--- {label} did not finish: "
                          f"{result.reason} ---\n"
                          f"Steps completed: "
                          f"{', '.join(result.fired) or '(none)'}\n")
                self._set_status(f"{label} stopped: {result.reason}")
                self._report_console_errors(scanner)
                return
            self._log(f"\n--- {label} finished ({result.reason}) ---\n")
            self._report_console_errors(scanner)
            captured = False
            if do_capture and not self._stop_flag:
                self._set_status("Capturing device config...")
                captures = []
                for cmd in PRESHIP_CAPTURE_CMDS:
                    if self._stop_flag:
                        break
                    self._log(f"\n--- Capturing: {cmd} ---\n")
                    out = capture_command(
                        self._ser, cmd, log=self._log,
                        stop=lambda: self._stop_flag)
                    captures.append((cmd, out))
                if captures:
                    captured = True
                    blob = self._capture_blob(captures)
                    try:
                        self.dlg.after(0, self._prompt_save_captures,
                                       blob, fname)
                    except Exception:
                        pass  # dialog was destroyed mid-operation
            self._set_status(f"{label} complete")
            # The capture flow's save-file prompt already confirms
            # completion; only pop up here when there was no capture to
            # save (and the user didn't stop the run themselves).
            if not captured and not self._stop_flag:
                self._notify_complete(label)
        except Exception as exc:
            self._log(f"\nERROR: {exc}\n")
            self._set_status("Error - see transcript")
        finally:
            ser, self._ser = self._ser, None
            if ser is not None:
                if self._stop_flag:
                    self._clear_stale_line(ser)
                try:
                    ser.close()
                except Exception:
                    pass
            self._finish()

    @staticmethod
    def _capture_blob(captures):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sep = "=" * 66
        return "".join(f"{sep}\n {cmd}   ({stamp})\n{sep}\n{out}\n\n"
                       for cmd, out in captures)

    def _confirm_overwrite(self, msg):
        """Ask a yes/no question and block the calling thread until
        answered - passed to ``preship_rules`` as its ``confirm``
        callback, so it's called from the background console worker
        thread, not the Tk main thread. ``_ask`` creates and waits on a
        real Tk window, which only the thread driving Tk's event loop may
        do safely, so the dialog itself is created via ``after(0, ...)``
        on the main thread while this thread blocks on an Event.
        """
        answered = threading.Event()
        result = {"yes": False}

        def _show():
            try:
                result["yes"] = _ask(
                    "Data Interface Already Configured", msg)
            finally:
                answered.set()

        try:
            self.dlg.after(0, _show)
        except Exception:
            # Dialog was destroyed mid-operation - nothing left to ask.
            return False
        answered.wait()
        return result["yes"]

    def _prompt_save_captures(self, blob, initial):
        if self._closing:
            return
        path = filedialog.asksaveasfilename(
            parent=self.dlg, defaultextension=".txt",
            initialfile=initial,
            filetypes=[("Text", "*.txt"), ("All files", "*.*")],
            title="Save device config capture")
        # final=True: the operation already finished, so don't let the
        # secret-scrub holdback sit on the tail of these messages.
        if not path:
            self._log("\n--- Capture not saved (no file chosen) ---\n",
                      final=True)
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(blob)
            self._log(f"\n--- Capture saved to {path} ---\n", final=True)
        except Exception as exc:
            self._log(f"\nERROR writing capture: {exc}\n", final=True)

    # ----------------------------------------------------- Actions menu
    def _on_actions_button_click(self, _event):
        # Runs on the widget-instance bindtag, ahead of Menubutton's own
        # class binding that would post a (nonexistent) menu - "break"
        # stops that class binding from ever firing for this click. A
        # raw <Button-1> binding bypasses ttk's own disabled-state
        # handling (unlike a plain button's command=), so check it here.
        if not self.actions_mb.instate(["disabled"]):
            self._toggle_actions_menu()
        return "break"

    def _toggle_actions_menu(self):
        if self._actions_popup is not None and self._actions_popup.winfo_exists():
            self._close_actions_menu()
        else:
            self._open_actions_menu()

    def _open_actions_menu(self):
        popup = tk.Toplevel(self.dlg)
        popup.overrideredirect(True)
        popup.configure(bg=C["border"])
        inner = tk.Frame(popup, bg=C["bg2"])
        inner.pack(padx=1, pady=1)
        for text, var in (
            ("Accept EULA",             self.act_eula_var),
            ("Check the 90-Day Eval",   self.act_eval_var),
            ("Run Initial Deployment",  self.act_deploy_var),
        ):
            ttk.Checkbutton(inner, text=text, variable=var,
                           style="ActionsMenu.TCheckbutton").pack(
                anchor="w", padx=10, pady=4)
        x = self.actions_mb.winfo_rootx()
        y = self.actions_mb.winfo_rooty() + self.actions_mb.winfo_height()
        popup.geometry(f"+{x}+{y}")
        # Closes on click-away (focus moves to a different top-level) or
        # a second click on the Actions button. NOT on clicking a
        # checkbox: focus_set() below makes the popup itself the focus
        # holder, and clicking a child checkbutton moves focus to THAT
        # widget - which fires <FocusOut> on the popup too, even though
        # focus never actually left it. Defer and check where focus
        # landed instead of closing on every FocusOut.
        popup.bind("<FocusOut>",
                  lambda _e: self.dlg.after(50,
                                            self._maybe_close_actions_menu))
        popup.focus_set()
        self._actions_popup = popup

    def _maybe_close_actions_menu(self):
        popup = self._actions_popup
        if popup is None or not popup.winfo_exists():
            return
        try:
            focused = popup.focus_get()
        except KeyError:
            focused = None
        if focused is None or not self._is_or_within(focused, popup):
            self._close_actions_menu()

    @staticmethod
    def _is_or_within(widget, ancestor):
        """True if *widget* is *ancestor* or one of its descendants."""
        w = widget
        while w is not None:
            if w == ancestor:
                return True
            w = getattr(w, "master", None)
        return False

    def _close_actions_menu(self):
        popup, self._actions_popup = self._actions_popup, None
        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass

    # --------------------------------------------------------- FDM flow
    def _start_fdm(self, action):
        host = self.fdm_ip_e.get().strip()
        pw   = self.fdm_pw_e.get()
        if not host or not pw:
            _dialog("Missing Fields",
                    "Device IP and password are required.", "warning")
            return
        fw = self.fw_e.get().strip()
        if action == "upgrade":
            if not fw:
                _dialog("Missing Firmware",
                        "Pick a firmware image first.", "warning")
                return
            if not os.path.isfile(fw):
                _dialog("Firmware Not Found",
                        f"File not found:\n{fw}", "warning")
                return
        user = self.fdm_user_e.get().strip() or "admin"
        self._begin(self._run_fdm, (action, host, user, pw, fw))

    def _start_actions(self):
        host = self.fdm_ip_e.get().strip()
        pw   = self.fdm_pw_e.get()
        if not host or not pw:
            _dialog("Missing Fields",
                    "Device IP and password are required.", "warning")
            return
        steps = [name for name, var in (
            ("eula",   self.act_eula_var),
            ("eval",   self.act_eval_var),
            ("deploy", self.act_deploy_var),
        ) if var.get()]
        if not steps:
            _dialog("No Actions Selected",
                    "Check at least one action in the Actions menu "
                    "first.", "warning")
            return
        user = self.fdm_user_e.get().strip() or "admin"
        self._begin(self._run_fdm_actions, (host, user, pw, steps))

    def _run_fdm_actions(self, host, user, pw, steps):
        client = FdmClient(host, username=user, password=pw,
                           log=lambda msg: self._log(msg, final=True))
        stop = lambda: self._stop_flag  # noqa: E731
        try:
            self._set_status(f"Connecting to https://{host} ...")
            client.login(wait=600.0, stop=stop)
            self._set_state("running")
            if "eula" in steps:
                self._set_status("Accepting EULA / initial provisioning...")
                client.accept_eula()
            if "eval" in steps:
                self._set_status("Starting 90-day evaluation...")
                client.start_evaluation()
            if "deploy" in steps:
                self._set_status("Deploying...")
                client.deploy(progress=lambda s:
                              self._set_status(f"Deploying... ({s})"),
                              stop=stop)
            self._log("\n--- FDM actions finished ---\n")
            self._set_status("Actions complete")
            self._notify_complete("Actions")
        except FdmStopped:
            self._log("\n--- FDM actions stopped by user ---\n")
            self._set_status("Stopped")
        except FdmError as exc:
            self._log(f"\nFDM ERROR: {exc}\n")
            self._set_status("FDM error - see transcript")
        except Exception as exc:
            self._log(f"\nERROR: {exc}\n")
            self._set_status("Error - see transcript")
        finally:
            self._finish()

    def _run_fdm(self, action, host, user, pw, fw):
        # FDM log lines are whole messages generated by our own client
        # (never partial device echo), so flush each one immediately -
        # the serial holdback would otherwise sit on the tail of a line
        # like "FDM login OK" until the next message arrives, which
        # during a firmware upload can be many minutes later.
        client = FdmClient(host, username=user, password=pw,
                           log=lambda msg: self._log(msg, final=True))
        stop = lambda: self._stop_flag  # noqa: E731
        try:
            self._set_status(f"Connecting to https://{host} ...")
            # The API takes minutes to come up after the console setup
            # (and restarts when its certificate changes); wait it out
            # here rather than making the user time the click.
            client.login(wait=600.0, stop=stop)
            self._set_state("running")
            if action == "webcert":
                self._set_status("Creating & assigning web certificate...")
                client.replace_web_cert()
                self._set_status("Deploying...")
                client.deploy(progress=lambda s:
                              self._set_status(f"Deploying... ({s})"),
                              stop=stop)
                self._set_status("Web certificate replaced - re-run "
                                 "the upgrade")
            elif action == "upgrade":
                self._set_status("Checking management web server "
                                 "certificate...")
                expired = client.web_cert_is_expired()
                if expired:
                    self._log("\n--- Upgrade aborted: management web "
                              "server certificate has expired ---\n")
                    self._set_status("Certificate expired - see "
                                     "transcript")
                    try:
                        self.dlg.after(0, self._prompt_expired_webcert_fix)
                    except Exception:
                        pass
                    return
                if expired is None:
                    self._log("(could not verify certificate expiration "
                              "- proceeding)\n")
                self._set_status("Uploading firmware...")
                last_mb = [-1]

                def upload_progress(sent, total):
                    mb = sent // (1024 * 1024)
                    if mb != last_mb[0]:
                        last_mb[0] = mb
                        self._set_status(
                            f"Uploading firmware... "
                            f"{mb}/{total // (1024 * 1024)} MB")
                    try:
                        self.dlg.after(0, self._set_progress_determinate,
                                       sent, total)
                    except Exception:
                        pass

                client.upload_upgrade(fw, progress=upload_progress,
                                      stop=stop)
                self._set_status("Starting upgrade...")
                client.start_upgrade()
                self._set_status("Upgrade running on device (~45 min)")
            self._log(f"\n--- FDM {action} finished ---\n")
        except FdmStopped:
            self._log(f"\n--- FDM {action} stopped by user ---\n")
            self._set_status("Stopped")
        except FdmError as exc:
            self._log(f"\nFDM ERROR: {exc}\n")
            self._set_status("FDM error - see transcript")
        except Exception as exc:
            self._log(f"\nERROR: {exc}\n")
            self._set_status("Error - see transcript")
        finally:
            self._finish()

    def _prompt_expired_webcert_fix(self):
        """Offer the same two Fix Web Cert options, right after an
        Upload Firmware & Upgrade attempt aborted because the
        management web server certificate has already expired."""
        if self._closing:
            return
        dlg = tk.Toplevel(self.dlg)
        dlg.title("Certificate Expired")
        dlg.configure(bg=C["bg"])
        dlg.resizable(False, False)
        _apply_icon(dlg)
        dlg.grab_set()
        tk.Frame(dlg, bg=C["red"], height=3).pack(fill="x")
        inner = ttk.Frame(dlg, padding=(22, 14, 22, 18))
        inner.pack()
        ttk.Label(inner, text="Management Web Server Certificate has "
                             "expired. Firmware updates will fail.",
                  wraplength=340, justify="left").pack(
            anchor="w", pady=(0, 14))

        def _local():
            dlg.destroy()
            self._start_fdm("webcert")

        def _third_party():
            dlg.destroy()
            self._open_third_party_cert_dialog()

        bf = ttk.Frame(inner)
        bf.pack(anchor="e")
        ttk.Button(bf, text="Cancel", command=dlg.destroy).pack(
            side="left", padx=(0, 6))
        ttk.Button(bf, text="Add Third-Party Cert...",
                   command=_third_party).pack(side="left", padx=(0, 6))
        ttk.Button(bf, text="Create Local Cert", command=_local).pack(
            side="left")

        dlg.update_idletasks()
        try:
            root = dlg.nametowidget(".")
            rx = root.winfo_x() + (root.winfo_width()
                                   - dlg.winfo_width()) // 2
            ry = root.winfo_y() + (root.winfo_height()
                                   - dlg.winfo_height()) // 2
            dlg.geometry(f"+{max(0, rx)}+{max(0, ry)}")
        except Exception:
            pass

    # ------------------------------------------- third-party web cert
    def _open_third_party_cert_dialog(self):
        if self._busy:
            _dialog("Busy", "Another operation is still running.",
                    "warning")
            return
        dlg = tk.Toplevel(self.dlg)
        dlg.title("Add Third-Party Certificate")
        dlg.configure(bg=C["bg"])
        dlg.resizable(False, False)
        _apply_icon(dlg)
        dlg.grab_set()
        tk.Frame(dlg, bg=C["accent"], height=3).pack(fill="x")
        inner = ttk.Frame(dlg, padding=(22, 14, 22, 18))
        inner.pack()
        ttk.Label(inner, text="Add Third-Party Certificate",
                  style="Sec.TLabel").pack(anchor="w")
        ttk.Label(inner,
                  text="Upload a CA-issued certificate and its private "
                       "key and assign it as the FDM management web "
                       "server certificate. Uses the Device IP / "
                       "Username / Password above.",
                  style="Hint.TLabel", wraplength=420,
                  justify="left").pack(anchor="w", pady=(4, 10))

        form = ttk.Frame(inner)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="Certificate Name", width=20,
                  anchor="w").grid(row=0, column=0, sticky="w",
                                   padx=4, pady=3)
        name_e = ttk.Entry(form, width=32)
        name_e.insert(0, "NetForge-3rdParty-Cert")
        name_e.grid(row=0, column=1, columnspan=2, sticky="ew",
                    padx=4, pady=3)
        _attach_context_menu(name_e)

        PEM_TYPES = [("Certificate / key files",
                     "*.pem *.crt *.cer *.key *.txt"),
                    ("All files", "*.*")]

        def _browse_row(row, label, filetypes, hint=""):
            ttk.Label(form, text=label, width=20, anchor="w").grid(
                row=row, column=0, sticky="w", padx=4, pady=3)
            entry = ttk.Entry(form, width=30)
            entry.grid(row=row, column=1, sticky="ew", padx=4, pady=3)
            _attach_context_menu(entry)

            def _browse():
                path = filedialog.askopenfilename(
                    parent=dlg, title=f"Select {label}",
                    filetypes=filetypes)
                if path:
                    entry.delete(0, "end")
                    entry.insert(0, path)

            ttk.Button(form, text="Browse...", command=_browse).grid(
                row=row, column=2, padx=4, pady=3, sticky="w")
            if hint:
                ttk.Label(form, text=hint, style="Hint.TLabel").grid(
                    row=row + 1, column=1, columnspan=2, sticky="w",
                    padx=4)
            return entry

        cert_e = _browse_row(
            1, "Certificate File", PEM_TYPES,
            hint="(the server/leaf certificate, PEM format)")
        chain_e = _browse_row(
            3, "Chain File", PEM_TYPES,
            hint="(optional - intermediate/root CA chain)")
        key_e = _browse_row(
            5, "Private Key File", PEM_TYPES,
            hint="(PEM format, matching the certificate)")

        ttk.Label(form, text="Private Key Passphrase", width=20,
                  anchor="w").grid(row=7, column=0, sticky="w",
                                   padx=4, pady=3)
        pass_e = ttk.Entry(form, width=32, show="*")
        pass_e.grid(row=7, column=1, columnspan=2, sticky="ew",
                    padx=4, pady=3)
        _attach_context_menu(pass_e)
        ttk.Label(form, text="(leave blank if the key isn't encrypted)",
                  style="Hint.TLabel").grid(row=8, column=1,
                                            columnspan=2, sticky="w",
                                            padx=4)

        bf = ttk.Frame(inner)
        bf.pack(anchor="e", pady=(14, 0))

        def _submit():
            name       = name_e.get().strip()
            cert_path  = cert_e.get().strip()
            chain_path = chain_e.get().strip()
            key_path   = key_e.get().strip()
            passphrase = pass_e.get()
            missing = []
            if not name:
                missing.append("certificate name")
            if not cert_path:
                missing.append("certificate file")
            if not key_path:
                missing.append("private key file")
            if missing:
                _dialog("Missing Fields",
                        "Fill in: " + ", ".join(missing), "warning")
                return
            try:
                with open(cert_path, "r", encoding="utf-8",
                         errors="replace") as f:
                    cert_pem = f.read()
                if chain_path:
                    with open(chain_path, "r", encoding="utf-8",
                             errors="replace") as f:
                        cert_pem = cert_pem.rstrip("\n") + "\n" + f.read()
                with open(key_path, "r", encoding="utf-8",
                         errors="replace") as f:
                    key_pem_raw = f.read()
            except OSError as exc:
                _dialog("File Error", f"Could not read a file: {exc}",
                        "error")
                return
            try:
                key_pem = decrypt_private_key_pem(key_pem_raw, passphrase)
            except FdmError as exc:
                _dialog("Private Key Error", str(exc), "error")
                return
            dlg.destroy()
            self._start_third_party_cert(name, cert_pem, key_pem)

        ttk.Button(bf, text="Cancel", command=dlg.destroy).pack(
            side="left", padx=(0, 6))
        ttk.Button(bf, text="Upload & Deploy", command=_submit).pack(
            side="left")

        dlg.update_idletasks()
        try:
            root = dlg.nametowidget(".")
            rx = root.winfo_x() + (root.winfo_width()
                                   - dlg.winfo_width()) // 2
            ry = root.winfo_y() + (root.winfo_height()
                                   - dlg.winfo_height()) // 2
            dlg.geometry(f"+{max(0, rx)}+{max(0, ry)}")
        except Exception:
            pass

    def _start_third_party_cert(self, name, cert_pem, key_pem):
        host = self.fdm_ip_e.get().strip()
        pw   = self.fdm_pw_e.get()
        if not host or not pw:
            _dialog("Missing Fields",
                    "Device IP and password are required.", "warning")
            return
        user = self.fdm_user_e.get().strip() or "admin"
        self._begin(self._run_third_party_cert,
                    (host, user, pw, name, cert_pem, key_pem))

    def _run_third_party_cert(self, host, user, pw, name, cert_pem,
                              key_pem):
        client = FdmClient(host, username=user, password=pw,
                           log=lambda msg: self._log(msg, final=True))
        stop = lambda: self._stop_flag  # noqa: E731
        try:
            self._set_status(f"Connecting to https://{host} ...")
            client.login(wait=600.0, stop=stop)
            self._set_state("running")
            self._set_status("Uploading third-party certificate...")
            client.upload_web_cert(name, cert_pem, key_pem)
            self._set_status("Deploying...")
            client.deploy(progress=lambda s:
                          self._set_status(f"Deploying... ({s})"),
                          stop=stop)
            self._set_status("Third-party certificate deployed")
            self._log("\n--- FDM add third-party cert finished ---\n")
            self._notify_complete("Third-party certificate")
        except FdmStopped:
            self._log("\n--- FDM add third-party cert stopped by "
                      "user ---\n")
            self._set_status("Stopped")
        except FdmError as exc:
            self._log(f"\nFDM ERROR: {exc}\n")
            self._set_status("FDM error - see transcript")
        except Exception as exc:
            self._log(f"\nERROR: {exc}\n")
            self._set_status("Error - see transcript")
        finally:
            self._finish()
