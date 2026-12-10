#!/bin/bash
# usage: dockerenv.sh repo/name tag -> prints the image config Env and history created_by lines mentioning rust
img=$1; tag=${2:-latest}
tok=$(curl -sf "https://auth.docker.io/token?service=registry.docker.io&scope=repository:$img:pull" | python3 -I -c "import json,sys;print(json.load(sys.stdin)['token'])")
man=$(curl -sf -H "Authorization: Bearer $tok" -H "Accept: application/vnd.docker.distribution.manifest.v2+json,application/vnd.oci.image.manifest.v1+json,application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json" "https://registry-1.docker.io/v2/$img/manifests/$tag")
cfg=$(echo "$man" | python3 -I -c "import json,sys;d=json.load(sys.stdin);print(d.get('config',{}).get('digest','') or 'INDEX:'+d['manifests'][0]['digest'])")
if [[ $cfg == INDEX:* ]]; then
  man=$(curl -sf -H "Authorization: Bearer $tok" -H "Accept: application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json" "https://registry-1.docker.io/v2/$img/manifests/${cfg#INDEX:}")
  cfg=$(echo "$man" | python3 -I -c "import json,sys;print(json.load(sys.stdin)['config']['digest'])")
fi
curl -sfL -H "Authorization: Bearer $tok" "https://registry-1.docker.io/v2/$img/blobs/$cfg" | python3 -I -c "
import json,sys;d=json.load(sys.stdin)
print([e for e in d['config'].get('Env',[]) if 'RUST' in e or 'CARGO' in e])
print([h.get('created_by','')[:160] for h in d.get('history',[]) if 'rust' in h.get('created_by','').lower()][:4])"
