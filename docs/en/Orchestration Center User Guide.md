<!--
Copyright (c) 2026 Huawei Technologies Co., Ltd.
All Rights Reserved.

SPDX-License-Identifier: Apache-2.0

   Licensed under the Apache License, Version 2.0 (the "License"); you may
   not use this file except in compliance with the License. You may obtain
   a copy of the License at

        http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
   WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
   License for the specific language governing permissions and limitations
   under the License.
-->
# Orchestration Center User Guide

> 中文版本：[中文](../zh/%E7%94%A8%E6%88%B7%E6%8C%87%E5%8D%97.md)

## 1. Feature Introduction

The Orchestration Center is a visual orchestration platform for multi-agent collaboration. It supports defining invocation relationships and execution flows between Agents through a graphical workflow designer. The backend uses a Python framework to parse workflows and drive Agent collaboration, helping users efficiently build, manage, and run complex Agent collaboration workflows.

### 1.1 Application Scenarios

- **Multi-Agent Collaboration Orchestration**: When business requires multiple agents to collaborate on complex tasks, define invocation relationships and execution order visually.
- **Workflow Template Management**: Save commonly used collaboration workflows as templates for reuse and sharing.
- **Intelligent Workflow Generation**: Automatically generate workflow plans based on natural language descriptions or PDF documents, lowering the barrier to orchestration.
- **Real-Time Process Monitoring**: Execute workflows in streaming mode and push runtime progress in real time for debugging and monitoring.

### 1.2 Capability Scope

The following REST API endpoints are exposed externally:

- **SOP Orchestration API**: Generate PSOP workflows based on natural language SOP text or PDF/TXT/MD files.
- **Intent Orchestration API**: Automatically plan and generate executable PSOP workflows based on natural language intent descriptions.
- **Search and Execute by Intent API**: Select an existing PSOP by task description and execute it via SSE. The center reports SSE `error` on no match (it does not forward the raw intent); this endpoint does not generate workflows. Generate and save a new workflow through the intent orchestration API first, then execute its returned ID.
- **Specified PSOP Execution API**: Execute a known workflow by PSOP ID, returning SSE streaming execution progress.
- **Agent List Query API**: Retrieve all available Agents in the system and their skill information.
- **Execution Result Query API**: Query the execution result of a workflow by execution ID.

### 1.3 Highlight Features

- **Visual Orchestration**: Provides a graphical workflow designer. Design Agent collaboration workflows by dragging, dropping, and connecting — no coding required.
- **Multi-Mode Generation**: Supports three workflow creation methods: PDF import, Graph Builder, and natural language orchestration, accommodating different user preferences.
- **Generation Modes**: Intent and PDF/SOP generation support Role binding (default) and Instance binding; role binding depends on the configured role catalog. See [Role Binding Pilot](Role%20Binding%20Pilot.md).
- **Intelligent Retrieval**: Retrieve historical workflows based on natural language intent, enabling quick reuse of existing processes.
- **Real-Time Streaming Execution**: Push execution progress in real time via SSE for frontend display and issue troubleshooting.

### 1.4 Implementation Principles

For the core workflow of the Orchestration Center, see: [OpenAN Quick Start, Section 3.1.4 Core Flow Verification](https://github.com/project-openan/docs/blob/main/en/quick_start.md#314-core-flow-verification).

### 1.5 Relationship with Related Features

| Related Feature | Relationship Description |
| --- | --- |
| Registry Center | The Orchestration Center retrieves the AgentCard list from the Registry Center to discover available Agents and their capabilities |

## 2. Starting the Service

### 2.1 Prerequisites

- **Node.js**: 20.19+ (20.x) or >=22.12 (Vite 8 engines: `^20.19.0 || >=22.12.0`)
- **Python**: 3.12 or later (for starting sample Agent services)

### 2.2 Starting the Service

#### 2.2.1 **Start the Registry Center Service**

   All Agent information displayed on the UI is retrieved from the Registry Center. For details, see the [Registry Center User Guide](https://github.com/project-openan/registry-center/blob/main/docs/en/Registry%20Center%20User%20Guide.md).

#### 2.2.2 **Start the Orchestration Center Backend Service**

Method 1: Install the Service Using a Script (Linux)

The Orchestration Center provides the `install_service.sh` script, which supports installing the Orchestration Center as a systemd service for easy service management and automatic startup on boot.

1. Configure Deployment Parameters (Optional)

The script's default configuration file is located at `etc/systemd/deploy.conf`. The following parameters can be modified as needed:

| Parameter Name | Default Value | Description |
| --- | --- | --- |
| INSTALL_DIR | /OpenA2A-T/orchestration-center | Service installation directory |
| PYTHON_PATH | {INSTALL_DIR}/venv/bin/python3 | Python interpreter path |
| SERVICE_NAME | orchestration-center | systemd service name |
| INSTALL_DEPS | false | Whether to automatically install dependencies (`etc/systemd/deploy.conf` defaults to `false`; the script's built-in fallback is `true`. Set it to `true` to run `pip install -r requirements.txt` during install; `--no-deps` only disables it explicitly) |

2. Create a Virtual Environment

Enter the project directory, create and activate the virtual environment:
```bash
cd {install_dir}/orchestration-center
python3 -m venv venv
source venv/bin/activate
```

3. Install the Service

Use the script to install the service (root privileges required):
```bash
cd {install_dir}/orchestration-center/bin
sudo ./install_service.sh install
```

Supported script commands:

| Command | Description |
| --- | --- |
| install | Install the systemd service |
| uninstall | Remove the systemd service |
| status | View service status |
| start | Start the service |
| stop | Stop the service |
| restart | Restart the service |
| enable | Enable automatic startup on boot |
| disable | Disable automatic startup on boot |

Optional parameters:
- `--dir=PATH`: Specify the installation directory
- `--python=PATH`: Specify the Python interpreter path
- `--no-deps`: Skip dependency installation

Example:
```bash
# Specify installation directory and Python path
sudo ./install_service.sh install --dir=/opt/my-orchestration --python=/usr/bin/python3

# Skip dependency installation (use when dependencies are already manually installed)
sudo ./install_service.sh install --no-deps
```

4. Start the Service

After installation is complete, use the following command to start the service:
```bash
sudo ./install_service.sh start
```

Or use the systemctl command:
```bash
sudo systemctl start orchestration-center
```

5. Check Service Status

```bash
sudo ./install_service.sh status
```

Or:
```bash
sudo systemctl status orchestration-center
```

6. View Startup Logs

```bash
journalctl -u orchestration-center -f
```

If you see `Uvicorn running on http://127.0.0.1:5001`, the startup is successful.

Method 2: Manual Startup (Windows)

1. Create a Virtual Environment

Open a cmd window, enter the project directory, and run:
```bash
python -m venv .venv
```

To specify a Python version:
```bash
{actual_python_install_path}/python.exe -m venv .venv
```

2. Activate the Virtual Environment
```powershell
.\.venv\Scripts\Activate.ps1
```

3. Install Project Dependencies
```bash
pip install -r .\requirements.txt
```

4. Start the Project
```bash
python -m orchestrate.start
```

Method 3: Manual Startup (Linux, non-systemd)

1. Create a Virtual Environment
```bash
python3 -m venv myproject_env
source myproject_env/bin/activate
```

2. Install Project Dependencies
```bash
pip install -r ./requirements.txt
```

3. Start the Project
```bash
nohup python -m orchestrate.start > orchestrate.log 2>&1 &
```

4. View Startup Logs
```bash
tail -f orchestrate.log
```

#### 2.2.3 **Install Frontend Dependencies and Start**

   Enter the `workflow-designer` directory under the installation directory:
   ```bash
   cd {install_dir}/workflow-designer
   npm install --force
   npm run dev
   ```
#### 2.2.4 **(Optional) Start Sample Agent Service**

   To view the full demo, start the sample Agent service (the Registry Center has no registered Agents by default; this script registers multiple Agents with the Registry Center and starts the corresponding services):

   ```bash
   cd {install_dir}
   python -m samples.start_agents_server
   ```
#### 2.2.5 **(Optional) Use the One-Click Start Script**

   `bin/start_samples.sh` is currently unusable: it checks for the removed `samples/preflow_orchestrator_demo.py` and runs `python -m samples.start_agents_server` from inside `samples/`. Use the 2.2.4 command from the repository root to start sample Agents, and start the backend and frontend separately as described in 2.2.2 and 2.2.3.
## 2.3 Security Configuration

The Orchestration Center supports multiple security configurations depending on your deployment scenario. Choose the appropriate level based on your environment.

### Local HTTP Development (Login Required)

HTTP disables encryption, not authentication. Use loopback for local tests:

```ini
ip=127.0.0.1
enable_https=false
verify_client=false
persistence_mode=file
access_password=<generated_password_hash>
```

Run `python generate_access_password.py` for the single `admin` account and paste the
`access_password=v4:...` line it prints. Keep actual server.conf local.

Older releases printed a bare 64-character SHA-256 value. That format is deprecated: a new
deployment refuses to start with it, and an existing deployment starts with a warning and
rewrites the value to bcrypt in server.conf after the next successful login. If the value
comes from `ORCH_ACCESS_PASSWORD` or server.conf is read-only, it cannot be rewritten; replace
it with the output of the generator yourself. `ORCH_ALLOW_LEGACY_ACCESS_PASSWORD=1` lets a new
deployment start with a legacy value during a migration.

Durable runs already submitted keep running across that rewrite: it changes only how the
password is stored, while a real password change still stops them. A run submitted before the
upgrade is accepted for up to 30 days after this release first started; after that it fails with
an error that starts with `LEGACY_CREDENTIAL_REVISION_EXPIRED:`, and its `error_code` field is
`LEGACY_CREDENTIAL_REVISION_EXPIRED`. Submit such a run again.

The bcrypt value contains `$`. In a Docker Compose `.env` file or YAML, write each `$` as `$$`
so Compose does not treat it as a variable. Missing authentication configuration rejects startup; there is no anonymous development mode.

### Production Mode (HTTPS + Login)

Use a trusted public HTTPS endpoint. Backend HTTPS and incoming client-certificate verification are independent:

```ini
enable_https=true
verify_client=false
client_verify_server=true
persistence_mode=postgresql
# mysql is also supported; connection profiles are in etc/conf/db/
```

For an empty SQL user store, inject `OC_ADMIN_INITIAL_PASSWORD` from a secret manager or configure
`admin_initial_password_file` to a protected password file. There is no built-in administrator password.
Existing users are not reset and do not require a bootstrap password again. On first login, change the
initial password in the web UI, then log in again before requesting an API token.
Self-registration is disabled by default; enable `auth.register.enabled=true` only when intended.

File mode uses `access_password` instead of SQL bootstrap. Database failures do not switch account
storage to file or allow anonymous access. Set `public_scheme=https` when the browser-facing gateway
uses HTTPS, even if its private backend connection uses HTTP.

### High-Security Mode (mTLS + HTTPS + Login)

For distributed deployments where services communicate over untrusted networks:

```ini
# etc/conf/server.conf
enable_https=true
verify_client=true            # Require client certificates for inbound connections
client_verify_server=true      # Verify remote server certificates for outbound connections
persistence_mode=postgresql
# SQL first boot uses the protected initial-admin secret described above.
```

All services must present valid certificates signed by a trusted CA during TLS handshake. See the [Certificate generation and SAN requirements](#generating-self-signed-certificates) for cross-team certificate setup.

### Security Configuration Summary

| Config | Development | Production (Nginx) | High Security (Distributed) |
|--------|------------|-------------------|---------------------------|
| `enable_https` | false | true | true |
| `verify_client` | false | false | true |
| `client_verify_server` | false (local self-signed testing only) | true | true |
| Authentication | File password hash | SQL accounts; explicit first-boot secret | SQL accounts; explicit first-boot secret |
| `persistence_mode` | file | postgresql | postgresql |
| Registration | N/A | Disabled by default; set `auth.register.enabled=true` to enable | Disabled by default; set `auth.register.enabled=true` to enable |
| Frontend | HTTP | HTTPS (via Nginx) | HTTPS (via Nginx) |
| Nginx cert | N/A | CA-signed | CA-signed |

The orchestration center verifies peer TLS certificates by default when connecting to the registry and agents. Set `client_verify_server=false` only for controlled local testing with self-signed certificates. If client credentials are needed, specify their file explicitly with `agent_credentials_file` or the `ORCH_AGENT_CREDENTIALS_FILE` environment variable; the service does not automatically load credentials from samples.

### Generating Self-Signed Certificates

> **Development, testing, and demos only:** this tool is designed for quick startup. Do not use any CA, server certificate, client certificate, or private key it generates in production. Production deployments must use a trusted public or enterprise CA and follow the organization's certificate-management policy.

For development or internal testing:

```bash
python -m generate_selfsign_cert etc/ssl serverAuth
```

New TLS certificates include SANs for `DNS:localhost`, `IP:127.0.0.1` and `IP:::1` by default.
For other endpoints, repeat `--dns` / `--ip` for the actual client-facing names; explicit options replace the default SAN list:

```bash
python -m generate_selfsign_cert etc/ssl-new serverAuth --dns orch.example.test --ip 192.0.2.10
```

SANs must match the host in the client URL; IP addresses require `--ip`. Setting CN or trusting a certificate does not fix missing SANs.
Existing certificates are not updated automatically, and the tool refuses to overwrite certificates or private keys.
For an existing deployment, generate into a new directory, back up and deploy the matching certificate/key pair, then restart.
Update client trust material where required; do not overwrite the CA store used to authenticate clients.
`dataSigning` does not add TLS SANs and rejects CLI SAN options.

This generates RSA 3072-bit certificates that comply with the built-in certificate validator. The command also produces the deployment file names that the configuration expects:

```bash
python -m generate_selfsign_cert etc/ssl serverAuth --plain-key
```

| File | Purpose |
|---|---|
| `server.cer` / `trust.cer` | Server certificate / trust anchor (same content) |
| `server_key.pem` | Encrypted private key, decrypted at startup with `cert_pwd` |
| `cert_pwd` | Key password, written automatically (no trailing newline) |
| `server_key_nopass.pem` | Unencrypted key (with `--plain-key`), for Nginx and the Host Agent |
| `server_RSA.cer` / `server_key_RSA.pem` | Copies under the original raw names, kept for compatibility |

The password is entered interactively, never as a shell argument. The backend defaults to
`etc/ssl/cert_pwd`, matching the generated path. For another directory, configure all four
`ssl_*` paths explicitly. Existing outputs are never overwritten. The password file is plaintext;
protect it together with the private keys and use service-account ACLs on Windows.

For separate signing test material, run `python -m generate_selfsign_cert etc/sign_cert dataSigning`.
This exports `sign.cer`, `sign_key.pem` and `cert_pwd`; it does not enable or change business signing.

For production, use certificates from a trusted CA (Let's Encrypt, Alibaba Cloud SSL, or enterprise CA).

### Cross-Node Deployment and Integration

When a client (for example, the workflow execution engine, or any system calling the orchestration REST API) runs on a different node from this service, complete the following:

**1. Server bind address**

`etc/conf/server.conf` defaults to `ip=127.0.0.1`, which listens on loopback only; other nodes cannot connect. For cross-node deployment, set the actual NIC IP or `0.0.0.0`, and open the service port (default 5001) between the nodes.

**2. Certificate SANs must cover the address clients use**

The host or IP in the client URL must appear in the server certificate SAN (see the generation command above). Note:

- Explicit `--dns` / `--ip` options **replace** the default loopback SAN list; if local access is still required, list `localhost` and `127.0.0.1` explicitly as well;
- When clients connect by IP (for example, `https://192.0.2.10:5001`), the IP must be added with `--ip`; DNS SANs and IP SANs are not interchangeable.

**3. Client integration with self-signed certificates**

| Approach | Suitable for | Notes |
|---|---|---|
| Skip certificate-chain verification (for example, engine-side `sslVerify=false`) | Development / testing | Behavior depends on the client API. Current Java engine center helpers use connection-local `TlsPolicy.insecure()` to skip both certificate and hostname checks; strict mode requires trusted CA and matching SAN. Other clients may skip only the chain. Never change global JVM TLS settings or confuse skipping trust with a required mTLS identity. |
| Import the trust certificate and keep verification on | Development / integration testing | Import this service's `trust.cer` into the client trust store and leave certificate verification enabled; use a trusted CA in production |

Importing the trust store on a Java client:

```bash
keytool -importcert -alias openan-orchestration -file trust.cer \
    -keystore client-trust.jks -storepass <password> -noprompt
```

Using the workflow execution engine as the integration example, a cross-node deployment requires updating the engine-side orchestration address (`orchUrl`) to the real service address; when verification is enabled, point the engine's CA certificate path at the trust store above and enable `sslVerify`.

If the server enables mutual TLS (`verify_client=true`), clients must additionally present a client certificate signed by `trust.cer`; otherwise the TLS handshake is rejected, regardless of any client-side verification skipping.


## 3. Usage

### Sandbox Verification

Open a saved workflow, or an editor workflow that has a workflow ID (imported from a template or
solution package, or a saved workflow with unsaved edits), and select sandbox verification.
New blank manual canvases have no workflow ID and must be saved before verification; role workflows
do not support the sandbox (see 4.3). Choose success/error/delay/negotiation and configure Stub responses. Start the run and inspect the
report, execution path, context trace, risks and Stub interactions; save reusable Stub templates
when appropriate. Reports can be listed and deleted; deleting an active run cancels it first.

A sandbox `pass` verifies structure and scheduling with Stubs, not real Agent business correctness.
SQL mode stores reports, Stub templates, PreFlow and solution-package records in the selected
database; built-in templates remain read-only release resources. File mode still requires a
persistent data directory. Keep the matching data volume for your mode across container
replacement. Formal execution records are separate.
See the [complete internal API paths](./Orchestration%20Center%20API%20Reference.md#8-sandbox-verification-interfaces).

### 3.1 Prerequisites

- The Registry Center service is started and running normally
- The Orchestration Center backend service is started and running normally
- The Orchestration Center frontend service has been successfully started
- The browser can normally access the Orchestration Center frontend page

### 3.2 Background Information

The Orchestration Center provides three workflow creation methods:

- **PDF Import**: Parse workflow descriptions from PDF documents to automatically generate a workflow
- **Graph Builder**: Build workflows in the role or instance editing palette according to the current generation mode: instance mode drags Agent cards, role mode drags approved roles/skills
- **Natural Language Orchestration**: Input a business intent description, and the backend automatically generates the corresponding workflow

When executing a workflow, the system pushes execution progress in real time via SSE (Server-Sent Events), allowing the frontend to display each Agent's request and response in real time.

### 3.3 Usage Limitations

- PDF parsing accepts "5. Interaction Flow" and numbering variants such as "6. Interaction Flow". Keep the English topic title. See [SPG import and defaults](SPG%20Import.md).
- Workflow IDs are automatically generated upon saving and do not support customization
- Agents started by the sample script are for demo purposes only; production environments should connect to real Agent services
- Role binding uses the approved `role_catalog_path` catalog for editing: users can add/delete role tasks, connect steps, and edit step names, task descriptions, roles and skills; instance tasks and `SelfLoop` cannot be added, unapproved skills are unavailable, and binding groups are preserved without an authoring UI. Mixed role/instance workflows have a read-only structure (role content and name, description and tags can be corrected when the catalog is available); role workflows whose exact catalog release is unavailable or empty are read-only. Role workflows do not support sandbox verification; execution requires the instance registry, scope and deployment admission described in the [Role Binding Pilot](Role%20Binding%20Pilot.md).

### 3.4 Operation Steps

1. **Access the Orchestration Center Interface**

   Open a browser and navigate to the frontend URL (e.g., `http://localhost:3003` for development, or `https://your-domain.com` for production).

2. **Login**

   HTTP and HTTPS both require login. Use the configured account; an unavailable account backend fails closed.

   - SQL bootstrap creates `admin` with your explicit first-boot secret. Change it in the UI and log in again; there is no fixed default password.
   - To register a new account (PostgreSQL/MySQL mode with `auth.register.enabled=true`), click the registration link on the login page.
   - In `file` mode, the username is `admin` and the password is the value set in `access_password` (before hashing).
   - To change the admin password in file mode, use the change-password dialog, or regenerate the value with `python generate_access_password.py` and replace `access_password`. A legacy SHA-256 value is rewritten to bcrypt automatically after a successful login.

3. **Configure the Service Address (Optional)**

   If the backend is not accessible at the default address, click the gear icon in the lower-right corner of the login page (or the upper-right corner on the main interface) to configure the backend IP, port, and connection mode (Direct IP or Nginx Gateway).

4. **View the Agent Library**

   The top navigation has four tabs: **Registry Center**, **Orchestration Center**, **Execution Center** and **Skill Center**. In the **Registry Center** tab, the Agent Library lists all Agents; search and filter by name or capability keywords, and click an Agent to view its details in the right panel.

5. **Create a New Workflow**

   Switch to the top **Orchestration Center** tab. Its home page provides four entry cards: **SolutionPackage Import**, **Graph Builder**, **Natural Language Orchestration** and **Manage Workflows**.
   Select a creation method:

     | Method | Operation Description |
     | --- | --- |
     | SolutionPackage Import | Upload a PDF file; the system parses, generates and saves a PSOP |
     | Graph Builder | Drag Agent cards or approved roles/skills onto the canvas and define execution order by connecting them; click a connection to set jump conditions |
     | Natural Language Orchestration | Input a business intent description; the backend automatically orchestrates, generates and saves a PSOP |

    **PDF Import:**

    Click the "SolutionPackage Import" option, select a PDF document to upload, and wait for the upload to complete.
    After uploading, users enter the detail view and can move to editing when needed. See Generation Mode below for the editable scope.

    **Note:** Only SolutionPackage-type PDF files are supported for import. A SolutionPackage is a standard solution package document format defined by TM Forum for describing solutions and interaction flows in the telecommunications industry. Refer to the [TM Forum website](https://www.tmforum.org/search?contentType=Asset&pageIndex=1&searchTerm=an%20l4%20solution%20package) for relevant standard documents and examples.

    **Graph Builder:**
    The steps below describe **Instance binding** mode. When the top "Generation mode" is **Role binding**, step 1 becomes dragging a role task from the approved role/skill palette; the remaining connection, branch-condition and save steps are the same. Role tasks can edit their description, role and skill, and cannot add instance tasks or `SelfLoop`.
    - Step 1: Add Agent cards:
     Drag the desired Agent cards from the area below the interface onto the blank canvas area.
    - Step 2: Configure Agent skills:
     Click an added Agent card on the canvas, and select the skill item to use from the pop-up options.
    - Step 3: Add more Agents:
     Repeat steps 1 and 2 to drag multiple Agents onto the canvas based on business requirements.
    - Step 4: Connect Agent cards:
     Hover the mouse over the "small blue dot" on the right side of an Agent card; the cursor will change to a crosshair. Hold down the left mouse button, drag to another Agent card, and release to complete the connection.
    - Step 5: Configure branch conditions:
     Click a connection that needs branch configuration, enter the jump condition in the "Branch Configuration" prompt box in the pop-up window, and save. Subsequent execution will follow different branch paths based on different conditions.
    - Step 6: Save the workflow:
     After all configuration is complete, click the "Save" button at the top of the canvas to create or update the workflow.

    **Natural Language Orchestration:**

    Click the "Natural Language Orchestration" card, enter a natural language description in the pop-up input box, and click the "Generate" button.
    The generated PSOP workflow appears in the current window in the edit view; it can be saved directly or modified before saving. See Generation Mode below for the editable scope.

    **Generation Mode (Role binding / Instance binding):**

    The "Generation mode" selector at the top of the interface defaults to "Role binding" and can be switched to "Instance binding". Graph Builder opens the role or instance editing palette according to the current mode. Role binding requires `role_catalog_path` (the bundled default is `spg-v1`); generation fails with a message when the catalog is unavailable. Pure role workflows are editable when their exact catalog release is available: users can add/delete role tasks, connect steps, and edit step names, task descriptions, roles and skills; instance tasks and `SelfLoop` cannot be added, draft and unapproved skills are unavailable, and binding groups are preserved without an authoring UI. Mixed role/instance workflows have a read-only structure (role content and metadata can be corrected when the catalog is available); when the exact catalog release is unavailable or empty, role workflows are read-only, original IDs remain visible and role/skill editing is disabled. Role workflows cannot use sandbox verification. Execution also requires the matching instance registry, authorization scope and `role_execution_mode=pilot` admission. See the [Role Binding Pilot](Role%20Binding%20Pilot.md) and the [REQ74 role execution contract](REQ74-role-execution.md).

6. **Save the Workflow**

   PDF import and natural language generation save automatically and return a `workflow_id`; for Graph Builder, click "Save" after configuring the workflow. The returned `workflow_id` is used for retrieval and execution.

7. **View Existing Workflows**

   Review saved PSOPs in "Manage Workflows" or the left list under "Orchestration Center", and use search to find them by name. Click any PSOP to view its details in the right panel.

8. **Execute a Workflow**

   Switch to the top **Execution Center** tab and open the **Workflow Execution** sub-tab. The left panel provides "Match", "History" and "Sandbox Reports" tabs:

   - In "Match", enter a user intent (Fuzzy), or switch to "Exact" to search by workflow name and filters;
   - Select the target PSOP in the left results; the center area displays its workflow, and SSE shows execution progress and results in real time;
   - **Instance workflows**: click "Execute";
   - **Role workflows**: in "Role execution arrangement", fill the scope (tenant, site, business object; leave all blank to use the server default scope) and click "Preview arrangement". Review each task's planned executor, qualified candidates and exclusion reasons; click a candidate to re-select manually, and the arrangement is re-previewed automatically. When the confirmation digest is valid and deployment admission has passed, click "Confirm & Execute". Changing scope or workflow makes the preview stale and requires another preview; confirmation is unavailable when role execution is not admitted locally. Without a usable key or admission, the center or Host returns or reports `ROLE_EXECUTION_NOT_ENABLED`/`ROLE_EXECUTION_NOT_ADMITTED` (see the [REQ74 contract](REQ74-role-execution.md));
   - Review past runs under "History" and sandbox verification reports under "Sandbox Reports".

## 4. FAQ

### 4.1 Why is the Agent library empty after startup?

**Symptom**: After opening the Registry Center tab, the Agent Library displays no Agents.

**Possible Causes**:

- The Registry Center service is not started
- The Orchestration Center backend service is not correctly configured with the Registry Center address
- The sample Agent service is not started (demo environment)

**Solutions**:

1. Confirm that the Registry Center service has been started normally
2. Check that the Registry Center address in the Orchestration Center backend configuration file is correct
3. To view the demo, run `python -m samples.start_agents_server` to start the sample Agent

### 4.2 Why does intent orchestration produce nothing, or semantic search always return empty?

**Symptom**: Intent orchestration fails or generates no PSOP; semantic search / agent matching always returns an empty list.

**Possible Causes**:

- No `chat` capability is configured (needed for intent orchestration, PSOP generation and default semantic search); `embed` is only needed when `retrieval.vector.enabled=true`, and `rerank` when `retrieval.vector.rerank=true`
- The environment variable named by a model entry's secret reference is not set

**Solutions**:

1. Copy `etc/config/models.yaml.example` to `etc/config/models.yaml` and add the `chat` entry you need under `models:` (both `model` and `url` are required); add `embed`/`rerank` when vector recall is enabled
2. Set the variable each entry names through `api_key_env` in the repository-root `.env` (never write secrets into the model file)
3. Restart the Orchestration Center so the settings take effect; if it still fails, look for `No model configured for capability 'chat'` in the backend log

See [Development Guide 4.2 LLM Module Configuration Guide](Orchestration%20Center%20Development%20Guide.md) and [`models.yaml.example`](../../etc/config/models.yaml.example) for the full field reference.

### 4.3 Why can't I use sandbox verification for a role workflow, or edit it in some cases?

Role workflows (the default "Role binding" mode) cannot use the instance sandbox: the editor toolbar button is disabled, and direct requests (including the detail-page entry) return HTTP 422 `ROLE_SANDBOX_NOT_SUPPORTED`. Role workflows are editable while their exact catalog release is available. When that release is unavailable or empty, the designer keeps original IDs visible and disables role/skill editing (Download design JSON remains available). Mixed role/instance workflows have a read-only structure; role content can be corrected when the catalog is available. To use the instance sandbox or freely author instance workflows, switch "Generation mode" to "Instance binding" and regenerate, or use Graph Builder in Instance binding mode. See the [Role Binding Pilot](Role%20Binding%20Pilot.md).
