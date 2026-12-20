# Run with make -f /path/to/this/Makefile from a configured pjproject tree.
source := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))desk.cpp
include build.mak

cma-desk: $(source)
	$(PJ_CXX) $(PJ_CXXFLAGS) -std=c++17 -Wall -o $@ $< $(PJ_LDXXFLAGS) $(PJ_LDXXLIBS)
