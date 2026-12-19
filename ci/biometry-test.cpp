// Include the private resolver in this test translation unit only.
#include <biometry/dbus/skeleton/daemon_credentials_resolver.cpp>

namespace
{
auto resolve(bool include_uid, const std::string& context)
{
    using core::dbus::types::Variant;
    ConnectionCredentials fields;
    if (include_uid)
        fields.emplace("UnixUserID", Variant::encode(std::uint32_t{1234}));
    if (!context.empty())
        fields.emplace("LinuxSecurityLabel", Variant::encode(
            std::vector<std::int8_t>(context.begin(), context.end())));

    auto message = core::dbus::Message::make_signal("/", "org.example.Test", "Credentials");
    auto writer = message->writer();
    writer << fields;
    ConnectionCredentials decoded;
    auto reader = message->reader();
    reader >> decoded;
    return credentials_from(decoded);
}
}

int main()
{
    using namespace std::string_literals;
    const auto context = "example (enforce)\0"s;
    if (resolve(false, {}) || resolve(true, {}) || resolve(false, context))
        return 1;
    if (resolve(true, "\0"s) || resolve(true, "example") || resolve(true, "example\0other\0"s))
        return 2;
    auto result = resolve(true, context);
    if (!result || result.get().user.id != 1234 || result.get().app.as_string() != "example")
        return 3;
}
