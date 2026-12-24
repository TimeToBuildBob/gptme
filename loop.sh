# Runs probe.py from the branch tip; reruns when a new commit lands; ends on a STOP file or after 35 minutes.
git config user.name probe; git config user.email probe@localhost
last=""; end=$((SECONDS + 2100)); n=0
while [ $SECONDS -lt $end ]; do
  git fetch -q origin "$GITHUB_REF_NAME" || { sleep 10; continue; }
  sha=$(git rev-parse FETCH_HEAD)
  if [ "$sha" != "$last" ]; then
    last=$sha
    git show "$sha:STOP" >/dev/null 2>&1 && exit 0
    git show "$sha:probe.py" > probe.py
    n=$((n + 1)); rm -rf shots; mkdir shots
    # macOS has no timeout(1)
    perl -e 'alarm 900; exec @ARGV' /tmp/venv/bin/python -u probe.py > shots/run.log 2>&1
    echo "exit $?" >> shots/run.log
    sed -E -i '' 's/[A-Za-z0-9_-]{32,}/<long>/g' shots/*.log
    cat shots/run.log
    rm -rf /tmp/pub; mkdir /tmp/pub; cp -R shots/. /tmp/pub/; echo "$sha" > /tmp/pub/SHA
    (cd /tmp/pub && git init -q -b out && git add . && git -c user.name=probe -c user.email=probe@localhost commit -qm "run $n" \
      && git push -qf "https://x-access-token:$GH_TOKEN@github.com/$GITHUB_REPOSITORY" "out:scratch/macos-desktop-6555-out-$IMG")
  fi
  sleep 8
done
