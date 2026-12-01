FROM registry.ddbuild.io/ci/evalya:v0.35.0

COPY --from=registry.ddbuild.io/images/docker:27.3.1 /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx
RUN selected_buildx="$(docker buildx version)" \
    && case "${selected_buildx}" in \
      "github.com/docker/buildx v"*-dd.*" "*) printf '%s\n' "${selected_buildx}" ;; \
      *) echo "Expected internal Buildx: ${selected_buildx}" >&2; exit 1 ;; \
    esac
