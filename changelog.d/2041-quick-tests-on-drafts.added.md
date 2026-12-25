- Draft pull requests now run a quick test set (#2041). It holds about 3,800 of the 12,000 or so
  tests, which together reach every line that the faster tests reach, plus every test in a file
  that the pull request changes. The check is advisory: the full suite, its 8 shards and the
  95% coverage floor are unchanged and still decide a merge.
