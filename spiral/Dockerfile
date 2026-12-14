# The Synapse image Spiral's homeserver runs, v1.165.0-spiral.3: Element's
# official image of the same Synapse version, with this branch's Python
# package in place of its own and the two modules beside it. The Rust
# extension module is unchanged, so it is taken from the official image as
# it is.
#
# From the repository root:
#   docker build -f spiral/Dockerfile -t synapse:v1.165.0-spiral.3 .

ARG SYNAPSE_VERSION=v1.165.0
FROM matrixdotorg/synapse:${SYNAPSE_VERSION}
# Pillow 13.0.0 and msgpack 1.2.4 (spiral.8 pinned them on 1.158) are in
# 1.165's own lock; the build fails if the base image ever has older ones,
# or Pillow without the codecs it had.
RUN python -c "import PIL, msgpack; from PIL import features; assert tuple(map(int, PIL.__version__.split('.')[:3])) >= (13, 0, 0), PIL.__version__; assert msgpack.version >= (1, 2, 4), msgpack.version; missing = [f for f in ('jpg', 'jpg_2000', 'webp', 'avif', 'libtiff', 'zlib') if not features.check(f)]; assert not missing, missing"
COPY synapse/ /usr/local/lib/python3.13/site-packages/synapse/
COPY spiral/modules/spiral_post_guard.py spiral/modules/spiral_member_hints.py /usr/local/lib/python3.13/site-packages/
# The patched modules must import.
RUN python -c "import synapse.rest.client.sync as s, synapse.rest.client.presence, synapse.handlers.presence as p, synapse.handlers.appservice, synapse.storage.databases.main.deviceinbox as di, synapse.appservice.scheduler as sch, synapse.storage.databases.main.end_to_end_keys as e2e, synapse.storage.databases.main.client_ips as cip, synapse.push.bulk_push_rule_evaluator as bpr; assert hasattr(s.SlidingSyncRestServlet, 'ALLOWED_PRESENCE') and hasattr(p, 'spiral_filter_presence_for_observer') and hasattr(di.DeviceInboxWorkerStore, 'get_local_to_device_recipients_between') and hasattr(sch, '_AppserviceBacklog') and hasattr(p.PresenceHandler, '_spiral_presence_is_held') and hasattr(e2e.EndToEndKeyWorkerStore, 'spiral_delete_e2e_cross_signing_for_user') and hasattr(cip.ClientIpWorkerStore, 'spiral_delete_client_ips_for_user') and hasattr(bpr, 'SPIRAL_SILENT_EVENT_TYPES')"
RUN python -c "import spiral_post_guard as g; g.SpiralPostGuard.parse_config({'draft_sender_regexes': ['@agent-.*:x']}); assert g.ACTION_SEQ_MAX == 100_000" \
    && python -c "import spiral_member_hints as h; h.SpiralMemberHints.parse_config({'agent_sender_regexes': ['@agent-.*:x']}); assert h.HINT_EVENT_TYPE == 'io.element.functional_members'"
