# Security

RoboTouch is a developer preview. There is no designated security mailbox,
published response SLA or long-term support policy at this stage.

## Report a concern

Use an established private channel to contact a maintainer. If you need a
contact, request one without describing the vulnerability publicly. Include
the Git commit, affected entry point, minimal reproduction conditions, impact
and any mitigation you have identified. Redact credentials, host addresses,
tokens and private data. Keep exploit details, SSH configuration, model files
and raw run artifacts out of public issues.

## Run trusted inputs

Deployment examples can launch processes and connect to external runtimes.
Use isolated environments, least privilege and trusted configuration files.
Keep control endpoints on trusted networks. Follow each model runtime's
guidance when handling checkpoints.

Validation of absolute POSIX paths for the three required `--remote-*`
directory options only checks syntax. Operators remain responsible for
directory permissions, runtime isolation and access control. Keep production
credentials outside the checkout and all test inputs. Package inspection
and CPU test results establish only the properties they cover.
