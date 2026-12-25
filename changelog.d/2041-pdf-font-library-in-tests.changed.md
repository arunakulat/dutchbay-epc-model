- The tests make PDFs with the font library that the product image uses,
  `libharfbuzz-subset0` (#2041). The runners and the cloud session hook now install it.
  Without it WeasyPrint reduced every font in Python, a path the product never takes, and
  that was most of the time of the PDF tests. No report changes.
