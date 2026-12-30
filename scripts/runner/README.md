# Temporary deployment runner

Build with `docker compose -f scripts/runner/compose.yaml build runner` and start
with `docker compose -f scripts/runner/compose.yaml up -d --wait`.
The runner and Docker-in-Docker daemon share only named work and TLS certificate
volumes. Neither host credentials nor the host Docker socket are mounted.
The inner Docker daemon needs a privileged container; use only for this trusted
repository's reviewed deployment job and remove it after the job completes.

Obtain a short-lived registration token through the repository's Actions API.
Inside the runner container, register using `./config.sh --unattended --ephemeral
--url https://github.com/Shushankranjan/LLM-Gateway --name gateway-demo-once
--labels gateway-deploy --work /runner-work --token <registration-token>`.
Never store or commit the registration token. Start `./run.sh` in that container.
The registration expires after one job. Inspect the queue before registration;
never use this runner for pull requests or untrusted code. For a retry, recreate
and register a fresh runner. Remove the containers and their dedicated named
volumes after deployment with `docker compose -f scripts/runner/compose.yaml down -v`.
This does not destroy the AWS demo.
