#pragma once

#include <array>
#include <chrono>
#include <cstdint>
#include <ostream>

namespace bang {
enum class EditPhase { Stage, Preview, Apply, Undo };

struct EditProfile {
    using Clock = std::chrono::steady_clock;
    struct Sample {
        uint64_t calls = 0;
        uint64_t nanoseconds = 0;
    };
    std::array<Sample, 4> samples{};
    Clock::time_point stage{};
    bool in_stage = false;

    void record(EditPhase phase, Clock::time_point start) {
        auto& sample = samples[static_cast<size_t>(phase)];
        ++sample.calls;
        sample.nanoseconds += std::chrono::duration_cast<std::chrono::nanoseconds>(
            Clock::now() - start).count();
    }

    void finish_stage() {
        if (in_stage) {
            record(EditPhase::Stage, stage);
            in_stage = false;
        }
    }

    void report(std::ostream& out) const {
        constexpr std::array names{"stage", "preview", "apply", "undo"};
        out << "{\"edits\":{";
        for (size_t i = 0; i < names.size(); ++i) {
            if (i) out << ',';
            out << '"' << names[i] << "\":{\"calls\":" << samples[i].calls
                << ",\"nanoseconds\":" << samples[i].nanoseconds << '}';
        }
        out << "}}\n";
    }
};

inline thread_local EditProfile* edit_profile = nullptr;

class EditTimer {
    EditProfile* profile;
    EditPhase phase;
    EditProfile::Clock::time_point start;
public:
    explicit EditTimer(EditPhase p)
        : profile(edit_profile), phase(p), start(profile ? EditProfile::Clock::now() : EditProfile::Clock::time_point{}) {}
    ~EditTimer() { if (profile) profile->record(phase, start); }
    EditTimer(const EditTimer&) = delete;
    EditTimer& operator=(const EditTimer&) = delete;
};
}
