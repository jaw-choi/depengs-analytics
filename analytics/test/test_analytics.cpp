#include "GameAnalytics.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <string>
int main(int argc, char** argv) {
    const int phase = argc > 1 ? std::atoi(argv[1]) : 1;
    auto t0 = std::chrono::steady_clock::now();
    {
        GameAnalytics a("penguin_defense", "test");
        std::printf("InRun before=%d\n", GameAnalytics::InRun());
        if (phase == 1) {
            GameAnalytics::BeginRun();
            std::printf("InRun after Begin=%d\n", GameAnalytics::InRun());
            GameAnalytics::Send("wave_end", 12, GameAnalytics::Props().Int("wave", 12).Num("dps", 123.5)
                .Bool("endless", false).Str("note", "q\"uote\nline").IntList("units_rock", {3, 1, 0}));
            GameAnalytics::EndRun();
            GameAnalytics::Send("tutorial_step", 2);
        }
        if (phase == 3) {  // 크래시 테스트: 판을 시작한 뒤 일부러 잘못된 메모리에 쓴다
            GameAnalytics::BeginRun();
            std::printf("crash now\n"); std::fflush(stdout);
            volatile int* p = nullptr; *p = 1;
        }
        t0 = std::chrono::steady_clock::now();
    }  // 소멸자: 최대 2초 대기
    auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t0).count();
    std::printf("shutdown_ms=%lld\n", (long long)ms);
    return 0;
}
