#!/bin/sh
# The site is static; the one thing it needs from the deployment is where the
# app lives, so the "Open the app" buttons point somewhere real.
set -e
printf '%s' "${APP_URL:-}" > /usr/share/nginx/html/app-url.txt
printf '%s' "${APP_ENVIRONMENT:-production}" > /usr/share/nginx/html/environment.txt
# Optional public Apple distribution URL (never a signing secret).
printf '%s' "${IOS_DOWNLOAD_URL:-}" > /usr/share/nginx/html/ios-url.txt

# The app serves its own version and pins its configured origin in the script.
# Limit the value before placing it in nginx configuration (no interpolation).
origin=${APP_URL:-}
origin=${origin%/}
config=/etc/nginx/denkzeug-installer.conf
: > "$config"
case "$origin" in
    *[!a-zA-Z0-9.:/-]*) exit 0 ;;
esac
if printf '%s\n' "$origin" | grep -Eq '^https://[a-zA-Z0-9][a-zA-Z0-9.-]*(:[0-9]+)?$'; then
    for script in install.sh install.ps1; do
        printf 'location = /%s { add_header Cache-Control "no-store" always; return 307 %s/%s; }\n' \
            "$script" "$origin" "$script" >> "$config"
    done
fi
