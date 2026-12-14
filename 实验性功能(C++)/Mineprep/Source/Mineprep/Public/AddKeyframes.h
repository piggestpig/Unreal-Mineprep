#pragma once

#include "Templates/SharedPointer.h"

class IDetailKeyframeHandler;

namespace Mineprep::AddKeyframes
{
void Register();
void Unregister();
TSharedRef<IDetailKeyframeHandler> MakeKeyframeHandler();
}
