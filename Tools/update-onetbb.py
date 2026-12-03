#!/usr/bin/env python3
# brings an upstream onetbb release into this package
#
#   Tools/update-onetbb.py <upstream onetbb checkout or archive>
#
# openusd's build_usd.py pins the onetbb release a vanilla build uses, this package follows it so
# usd plugins built against a vanilla install find the same tbb, under the same library name

import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "Sources", "OneTBB")
INCLUDE = os.path.join(TARGET, "include", "OneTBB")
SOURCE = os.path.join(TARGET, "tbb")

# the package keeps every header under OneTBB/ so it never shadows another tbb on the search path
PREFIX = re.compile(r'(#\s*include\s*["<])(oneapi/tbb[^">]*[">])')


# upstream hands the linker an export list on apple and linux, swiftpm cannot pass one to a dependency,
# so exported classes say so themselves, which keeps their typeinfo and vtables public like upstream's
EXPORT = ("""#elif defined(_WIN32) || defined(__unix__) || defined(__APPLE__) // Use .def files for these
    #define _EXPORT
""", """#elif defined(_WIN32) // Use .def files for these
    #define _EXPORT
#elif defined(__unix__) || defined(__APPLE__)
    #define _EXPORT __attribute__((visibility("default")))
""")

# upstream builds for x86 with -mwaitpkg and -mrtm, swiftpm takes no such flags in a dependency,
# so the few functions that use those instructions ask for them, each is behind a cpu check already
WAITPKG = ("inline void prolonged_pause() {\n", """#if __TBB_WAITPKG_INTRINSICS_PRESENT && (__clang__ || __GNUC__)
__attribute__((target("waitpkg")))
#endif
inline void prolonged_pause() {
""")
RTM = [(f"static inline {function}() {{\n", f"""#if __TBB_TSX_INTRINSICS_PRESENT && (__clang__ || __GNUC__)
__attribute__((target("rtm")))
#endif
static inline {function}() {{
""") for function in ("unsigned int begin_transaction", "void end_transaction", "void abort_transaction",
                      "unsigned char is_in_transaction")]


def patch(path, replacements):
  text = open(path).read()
  for old, new in replacements:
    if text.count(old) != 1:
      sys.exit(f"{path} changed upstream, check its patch in this script")
    text = text.replace(old, new)
  with open(path, "w") as f:
    f.write(text)


def nested_includes():
  """headers included inside a namespace or an enum, and everything those include in turn,
  which a module may only take as text"""
  found = set()
  for folder, _, files in os.walk(INCLUDE):
    for name in files:
      if not name.endswith(".h"):
        continue
      path = os.path.join(folder, name)
      text = open(path, errors="ignore").read()
      text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
      text = re.sub(r"//[^\n]*", "", text)
      depth = 0
      for line in text.splitlines():
        match = re.match(r'\s*#\s*include\s*"([^"]+)"', line)
        if match and depth > 0:
          found.add(os.path.relpath(os.path.normpath(os.path.join(folder, match.group(1))), INCLUDE))
        if not line.lstrip().startswith("#"):
          depth += line.count("{") - line.count("}")
  # whatever a nested header includes lands inside the same braces
  pending = list(found)
  while pending:
    path = os.path.join(INCLUDE, pending.pop())
    for match in re.finditer(r'#\s*include\s*"([^"]+)"', open(path, errors="ignore").read()):
      child = os.path.relpath(os.path.normpath(os.path.join(os.path.dirname(path), match.group(1))), INCLUDE)
      if child not in found and os.path.isfile(os.path.join(INCLUDE, child)) and "_config" not in child:
        found.add(child)
        pending.append(child)
  return sorted(found)


def copy(source, destination, rewrite):
  for folder, _, files in os.walk(source):
    for name in files:
      path = os.path.join(folder, name)
      relative = os.path.relpath(path, source)
      # swiftpm takes a c target with a main.cpp for an executable
      if relative == "main.cpp":
        relative = "notmain.cpp"
      out = os.path.join(destination, relative)
      os.makedirs(os.path.dirname(out), exist_ok=True)
      if rewrite and name.endswith((".h", ".cpp", ".hpp")):
        with open(path, errors="surrogateescape") as f:
          text = PREFIX.sub(lambda m: m.group(1) + "OneTBB/" + m.group(2), f.read())
        with open(out, "w", errors="surrogateescape") as f:
          f.write(text)
      else:
        shutil.copy2(path, out)


def main():
  upstream = os.path.abspath(sys.argv[1])

  for folder in ("oneapi", "tbb"):
    shutil.rmtree(os.path.join(INCLUDE, folder), ignore_errors=True)
    copy(os.path.join(upstream, "include", folder), os.path.join(INCLUDE, folder), True)

  export = os.path.join(INCLUDE, "oneapi", "tbb", "detail", "_export.h")
  text = open(export).read()
  if EXPORT[0] not in text:
    sys.exit("_export.h changed upstream, check the export patch in this script")
  with open(export, "w") as f:
    f.write(text.replace(*EXPORT))

  textual = "".join(f'  textual header "OneTBB/{path}"\n' for path in nested_includes())
  with open(os.path.join(TARGET, "include", "module.modulemap"), "w") as f:
    f.write(f'module OneTBB {{\n  umbrella header "OneTBB/OneTBB.h"\n{textual}  export *\n}}\n')

  shutil.rmtree(SOURCE, ignore_errors=True)
  copy(os.path.join(upstream, "src", "tbb"), SOURCE, True)
  patch(os.path.join(SOURCE, "scheduler_common.h"), [WAITPKG])
  patch(os.path.join(SOURCE, "misc.h"), RTM)
  for name in ("CMakeLists.txt", "tbb.rc"):
    if os.path.exists(os.path.join(SOURCE, name)):
      os.remove(os.path.join(SOURCE, name))

  for name in ("LICENSE.txt", "README.md", "third-party-programs.txt"):
    if os.path.exists(os.path.join(upstream, name)):
      shutil.copy2(os.path.join(upstream, name), os.path.join(TARGET, name))

  version = open(os.path.join(INCLUDE, "oneapi", "tbb", "version.h")).read()
  major, minor, patch = (re.search(r"#define TBB_VERSION_%s (\d+)" % part, version).group(1)
                         for part in ("MAJOR", "MINOR", "PATCH"))
  binary = re.search(r"#define __TBB_BINARY_VERSION (\d+)", version).group(1)
  print(f"onetbb {major}.{minor}.{patch}, binary version {binary}")


if __name__ == "__main__":
  main()
