FROM docker:28-cli@sha256:625d9431a9f54c5a2bc90f24f0e1c3d55b1349fd857dd85035f98c2c9acbdd4d AS dockercli
FROM public.ecr.aws/aws-cli/aws-cli@sha256:6666d51cf623c206e4539b35bcedffa80114c2440a0322bf268921e7565b8ec9 AS awscli
FROM ghcr.io/actions/actions-runner:2.339.1@sha256:c42d2486c3e48af611257202bf1616cceaa916d5b56d5a1c84a5a138d206e84f
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3-venv ca-certificates curl unzip && rm -rf /var/lib/apt/lists/*
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins
COPY --from=awscli /usr/local/aws-cli /usr/local/aws-cli
RUN ln -s /usr/local/aws-cli/v2/current/bin/aws /usr/local/bin/aws && mkdir -p /runner-work && chown runner:runner /runner-work
USER runner
WORKDIR /home/runner
ENTRYPOINT ["/bin/bash", "-c", "sleep infinity"]
