- Four repository rule checks run faster with the same findings (#2041). The debt boundary,
  argparse and Typer checks no longer parse a file whose text does not name what they look
  for, and the module coverage map check no longer parses the test files, which it never used.
