/* A sample card module for the picker's metadata tests (tests/test_module_meta.py). It is never loaded: the tests
 * read only its .pilot.meta section. Rebuild with tests/fixtures/card/build_sample.sh. */
#include "pilot.h"

PILOT_MODULE_META("sample", PILOT_FEATURE_MEMORY_APPFW | PILOT_FEATURE_GUARD,
                  "{\"name\":\"Sample feature\",\"method\":13,\"status\":\"untested\",\"firmware\":\"6.02\","
                  "\"options\":["
                  "{\"key\":\"hs10bit\",\"title\":\"XAVC HS 4:2:2 playback message\",\"type\":\"bool\",\"default\":\"on\"},"
                  "{\"key\":\"mode\",\"title\":\"Open gate\",\"type\":\"enum\",\"choices\":[\"off\",\"4k\",\"5.7k\"],"
                  "\"default\":\"off\"},"
                  "{\"key\":\"delay\",\"title\":\"Delay (s)\",\"type\":\"int\",\"min\":0,\"max\":10,\"default\":\"2\"}]}");

PilotStatus pilot_module_init(const PilotApi *api) {
    (void)api;
    return PILOT_STATUS_OK;
}
