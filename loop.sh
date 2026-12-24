# Runs probe.py from the branch tip; reruns for each new commit; ends on a STOP file or after 42 minutes.
last=""; end=$((SECONDS + 2520)); n=0
while [ $SECONDS -lt $end ]; do
  git fetch -q origin "$GITHUB_REF_NAME" || { sleep 5; continue; }
  sha=$(git rev-parse FETCH_HEAD)
  if [ "$sha" != "$last" ]; then
    last=$sha
    git show "$sha:STOP" >/dev/null 2>&1 && exit 0
    git show "$sha:probe.py" > probe.py
    n=$((n + 1)); rm -rf out; mkdir out
    # macOS has no timeout(1)
    perl -e 'alarm 420; exec @ARGV' /tmp/venv/bin/python -u probe.py > out/run.log 2>&1
    echo "exit $?" >> out/run.log
    rm -rf /tmp/pub; mkdir /tmp/pub; cp -R out/. /tmp/pub/; echo "$sha" > /tmp/pub/SHA
    (cd /tmp/pub && git init -q -b out && git add . && git -c user.name=probe -c user.email=probe@localhost commit -qm "run $n" \
      && git push -qf "https://x-access-token:$GH_TOKEN@github.com/$GITHUB_REPOSITORY" "out:scratch/macwalk-d714-out")
  fi
  sleep 5
done
