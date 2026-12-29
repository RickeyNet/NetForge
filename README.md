# NetForge

NetForge is a Windows desktop app for staging Cisco equipment. **Generator** builds IOS configurations for Catalyst access, distribution, and edge switches. **Provisioner** takes Firepower Threat Defense (FTD) firewalls through first boot, firmware upgrades, and preparation for central management.

[Download for Windows](https://github.com/RickeyNet/NetForge/releases/latest) · [Run from source](#run-from-source) · [Switch configuration](#switch-configuration) · [Firewall provisioning](#firewall-provisioning) · [Release notes](RELEASE_NOTES.md)

![Generator showing the two routed uplink addresses for NORTH-DIST-01 alongside the resulting IOS interface and OSPF commands](docs/screenshots/generator.png)

*The screenshots use a fictional North Campus site and the built-in Coral theme.*

## Quick start

Download the `.exe` from the [latest release](https://github.com/RickeyNet/NetForge/releases/latest) and run it from a writable folder on Windows 10 or 11. No installer or Python installation is required.

You can generate and review a switch configuration offline without connecting a device. Switch pushes and FTD console steps use a serial cable. The FTD firmware and deployment tools need network access to the firewall's management IP.

Press **Ctrl+1** for Generator, **Ctrl+2** for Provisioner, or **F1** for shortcuts. The **How-To Guide** tab has searchable setup instructions.

## Switch configuration

1. **Model & Site** — Select a switch model and site profile. The model defines the available ports and stack size. The profile supplies site defaults.
2. **Port Assignments** — Review the default roles and descriptions. Edit individual ports or whole ranges. NetForge applies the configured disabled-port template to unused ports.
3. **Switch Details** — Enter the hostname, local users, credentials, and addresses. For Layer 3 profiles, fill in the routed uplinks, loopbacks, VLAN interfaces (SVIs), and routing details as needed. Click **Generate Config** to review the IOS commands.

![Port assignments mapping two routed uplinks, two trunks, data and voice ranges, and six reserved ports](docs/screenshots/port-assignments.png)

In this example, ports 1 and 2 share the **Routed Uplink** role. Each gets its own address in step 3, so the same template produces the two distinct interface blocks in the preview above.

NetForge blocks generation if it finds malformed IPv4 addresses, invalid masks or VLAN IDs, or duplicate interface assignments. Missing role variables and ports outside the selected model's range produce warnings. Review the preview for blank values and remaining placeholders before delivery.

- **Copy or save:** Copy the full configuration or just a section, such as VLANs or Routing. Save a text file using a filename pattern such as `{{ hostname }}_{{ work_order }}`.
- **Push to Switch:** Select the console port and baud rate to send commands line by line. Optionally run `write memory` and capture `show version`, `show interfaces status`, and `show running-config`. The transcript summarizes flagged commands by line number.

### Reusable settings

| Tab | What to define |
| --- | --- |
| **Base Settings** | Named sets of shared IOS commands, including AAA, SSH, logging, and disabled ports. Search across sections or add custom blocks before or after the interfaces. |
| **Switch Models** | Port groups, stack members, provision type, and out-of-band management ports. |
| **Interface Roles** | Jinja2 command templates for access ports, trunks, and routed links. Preview sample output before assigning a role. |
| **Site Profiles** | A base set, VLANs, role variables, port assignments, local users, DNS, NTP, ACLs, and Layer 3 defaults. Enable per-switch VLAN overrides where needed. |

Layer 3 profiles support multiple loopbacks, routed interfaces, SVIs with DHCP helpers, static routes, OSPF, and BGP. For BGP, define local and peer ASNs, advertised networks, redistribution, and aggregates in the profile. Supply neighbor addresses and passwords per switch.

<details>
<summary>See the routed uplink template and BGP editor</summary>

**Interface Roles** previews the commands with sample addresses. Variables supplied by the profile appear as placeholders.

![Routed uplink template with description, IP, mask, and OSPF process variables and its sample IOS preview](docs/screenshots/interface-role.png)

**Site Profiles** can define multiple peers with different remote ASNs. Here two /25 networks are summarized as one /24.

![BGP editor showing two transit peers, two advertised networks, and a summary-only aggregate](docs/screenshots/bgp.png)

</details>

### Start from a template pack

The repository includes [Layer 2 access](template_packs/cisco_l2_baseline/) and [Layer 3 distribution](template_packs/cisco_l3_baseline/) examples. **File → Import Settings** expects a ZIP with the four JSON files at its root. From the repository root, run this in PowerShell for Layer 3, or substitute `cisco_l2_baseline` for Layer 2:

```powershell
Compress-Archive -Path .\template_packs\cisco_l3_baseline\*.json -DestinationPath .\cisco_l3_baseline.zip
```

Use **File → Export Settings** first if you want to keep your current switch settings. Importing replaces matching files. Select the ZIP, then replace the example values in **Site Profiles** and **Base Settings** using the [pack's placeholder guide](template_packs/README.md).

## Firewall provisioning

Open **Provisioner** to stage a Cisco FTD firewall. Save recurring connection and interface settings as a named profile, then follow the three tabs:

| Stage | Connection | What NetForge does |
| --- | --- | --- |
| **1. Pre-Stage: Console** | Serial | Runs the first-boot prompts, changes the admin password, and sets the management address, gateway, hostname, and DNS. |
| **2. Pre-Stage: FDM** | HTTPS | Uses the Firepower Device Manager REST API to accept the EULA, start a 90-day evaluation, deploy changes, or upload a local firmware image and start an upgrade. |
| **3. Pre-Ship** | Serial | Configures Firepower Management Center (FMC) registration on the firewall, sets up management interfaces, and optionally captures device details for the site record. |

![FDM controls for evaluation, deployment, expired web certificate replacement, and firmware upload](docs/screenshots/ftd-fdm.png)

If an upgrade reports **“The chosen certificate has already expired,”** use **Fix Web Cert (Expired)**. NetForge creates and deploys a new self-signed management certificate. Once deployment finishes, run the upgrade again.

<details>
<summary>See first-boot setup and pre-ship capture</summary>

**Run Initial Setup** uses the selected COM port and baud rate. The transcript shows progress and reports console errors.

![Console setup for a sample firewall with management address, gateway, hostname, and DNS settings](docs/screenshots/ftd-console.png)

**Capture Config Only** collects manager, network, routing, and version output without rerunning registration. The suggested filename includes the date, site, and rack number.

![Pre-Ship form with FMC registration, data-interface management, and site and rack fields for the capture file](docs/screenshots/ftd-pre-ship.png)

</details>

## Data and security

NetForge stores settings as JSON in `data/` beside the executable. When running from source, it uses `data/` at the repository root.

- **Settings ZIPs** include switch models, roles, site profiles, base settings, and the theme when present. They exclude Provisioner profiles (`ftd_profiles.json`), recent items, and hidden-item preferences. Only import ZIPs you trust.
- **Credentials are stored in plain text.** Saved profiles can contain passwords and registration keys. Generated configurations, captures, and exported settings can also contain secrets. Transcript redaction does not protect those files. Keep them out of source control and shared folders.
- **FDM uses HTTPS without verifying the device certificate.** Use a trusted staging network and confirm the management IP before connecting.

## Run from source

Use Python 3.13 with Tkinter. In PowerShell:

```powershell
git clone https://github.com/RickeyNet/NetForge.git
cd NetForge
py -3.13 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe NetForge.py
```

[requirements.txt](requirements.txt) installs Jinja2 for templates, pyserial for console access, and cryptography for generating replacement web certificates.

### Build the Windows executable

After setting up the virtual environment, run `.\build.bat` to create `dist\NetForge_v<version>.exe`. The [PyInstaller spec](NetForge.spec) bundles the entire `data/` folder, so build from a clean copy containing only distributable settings.

## License

[MIT](LICENSE)
