/*
 * Card-loader test module (plans/card-erlla.md, milestone M1). GPL-3.0-only.
 *
 * The smallest useful module: it logs one line through the module-scoped log and
 * returns OK, so a successful run shows the loader listed it, read its .pilot.meta,
 * staged it, resolved its init symbol, bound its API, and called it.
 */
#include "pilot.h"

PILOT_MODULE_META("hello", PILOT_FEATURE_LOG,
                  "{\"name\":\"Hello (loader test)\",\"method\":null,\"status\":\"untested\","
                  "\"firmware\":\"6.02\",\"options\":[]}");

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print)
        return PILOT_STATUS_INVALID_ARGUMENT;
    return api->mlog->print(api->mlog, "hello module: card loader is running");
}
