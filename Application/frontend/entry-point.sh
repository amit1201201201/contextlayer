#!/bin/sh

echo "Injecting runtime environment variables..."
sed -i 's|<head>|<head>\n<script src="assets/env-config.js"></script>|' /usr/share/nginx/html/index.html

cat << EOF > /usr/share/nginx/html/assets/env-config.js
window.RUNTIME_ENV = {
    AZURE_TENANT_ID: "$AZURE_SSO_TENANT_ID",
    AZURE_CLIENT_ID: "$AZURE_SSO_CLIENT_ID",
    AZURE_REDIRECT_URI: "$AZURE_REDIRECT_URI",
};
EOF

# Where nginx sends /api, /platform/v1 and /helix/api (see nginx.conf). The defaults are the compose / AKS
# service names; Azure Container Apps sets its internal app URLs.
: "${AGENTFABRIC_UPSTREAM:=http://backend:7860}"
: "${PLATFORM_UPSTREAM:=http://platform:8007}"
: "${HELIX_UPSTREAM:=http://contextlayer:8100}"
sed -i -e "s|__AGENTFABRIC_UPSTREAM__|${AGENTFABRIC_UPSTREAM}|g" \
       -e "s|__PLATFORM_UPSTREAM__|${PLATFORM_UPSTREAM}|g" \
       -e "s|__HELIX_UPSTREAM__|${HELIX_UPSTREAM}|g" /etc/nginx/conf.d/default.conf
echo "Backends: api -> ${AGENTFABRIC_UPSTREAM}, platform -> ${PLATFORM_UPSTREAM}, helix -> ${HELIX_UPSTREAM}"

echo "Environment injection complete."
# Start nginx server in the foreground
exec nginx -g 'daemon off;'
