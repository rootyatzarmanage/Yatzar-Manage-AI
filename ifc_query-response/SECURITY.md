# Local deployment and data handling

Use a trusted single-user workstation. Keep the HTTP interface, PostgreSQL and Ollama bound to loopback. Never publish the session URL, proxy the app to a network, or use the embedded Python HTTP server as a shared service. The browser session expires after one hour.

## Persistence

- The ignored .runtime directory holds a generated database password, the active file pointer and local IFC copies. The database volume holds indexes and application records. The models volume stores Ollama weights. The ignored .vendor directory holds upstream code and its environment.
- Ending the session, changing files and stopping containers retain data. Save results exports contain project information. Store them outside the repository. Failed imports can also leave records. Protect the workstation, backups and Docker volumes according to your organization's retention policy. Application-level encryption at rest is not implemented.
- Use trusted files only. Native IFC parsing occurs in the application process. File size and geometry limits cannot prevent every resource exhaustion case.
- The application uses loopback inference and disables cloud providers in its configuration. Setup downloads dependencies. A Python socket hook does not isolate native libraries or other processes. Use host or container egress controls and verify offline operation on the target network.

## Before shared production use

Require identity-based access, project isolation, encryption and key management, audit logging, tested deletion and restore, resource isolation for uploads, dependency and container review, pinned release artifacts, load tests and incident procedures. The database bootstrap user has elevated privileges. Separate migration and runtime roles before deployment. Review upstream license terms with the project owner.

Before committing, inspect git status and the staged diff. Never force-add ignored dependencies, secrets, customer models, private URLs, logs or exports. Report security issues privately to the repository owner with sanitized reproduction steps.
