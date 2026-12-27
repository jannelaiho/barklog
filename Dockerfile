# For Linux with a microphone. compose.yaml gives it the microphone, a volume and your time zone.
FROM python:3.13-slim-trixie

RUN apt-get update \
  && apt-get install -y --no-install-recommends libportaudio2 \
  && rm -rf /var/lib/apt/lists/*

COPY . /src
RUN pip install --no-cache-dir --root-user-action=ignore "/src[mqtt]" && rm -rf /src

# 1000 is the first user on most systems, so a config.toml that only you can read works too.
# A new volume takes over the owner of /data.
RUN useradd --uid 1000 --no-create-home barklog && install -d -o barklog -g barklog -m 700 /data
ENV XDG_DATA_HOME=/data XDG_CONFIG_HOME=/config
USER barklog

ENTRYPOINT ["barklog"]
CMD ["run", "--wait-for-clock"]
