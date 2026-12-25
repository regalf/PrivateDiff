// Synthetic demo file (not engine code)
#include <cstdio>
#include <string>

int main()
{
    std::string greeting = "our added greeting";
    std::printf("%s\n", greeting.c_str());
    std::printf("shared line\n");
    std::printf("tail added by us\n");
    return 0;
}
