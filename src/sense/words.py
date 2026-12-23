"""Gợi ý từ tiếng Việt khi gõ bằng đầu: gõ không dấu cũng ra từ có dấu.

Danh sách nằm sẵn trong mã, xếp từ hay dùng đến ít dùng. Từ bạn vừa gõ chỉ được nhớ trong lần chạy
này và không ghi ra đĩa, vì có thể bạn đang gõ mật khẩu.
"""

from __future__ import annotations

from typing import Dict, List
import unicodedata

_COMMON = """
là và có không của tôi một cho người được đã các trong anh em này đến với thì ở những ra để khi nhà làm mình
bạn cũng đi rồi như nó sẽ chị về lại đang mà nhưng gì vào rất nhiều con ngày ông bà vì biết hay nói năm chỉ
còn thấy từ đó cần hơn sao nào mới lên trên ai cảm ơn xin chào vậy nếu muốn phải xem ăn uống giúp nước cái
hai ba bốn sáu bảy tám chín mười trăm nghìn triệu xuống nữa tới sau trước giờ hôm nay mai qua sáng trưa chiều
tối đêm tuần tháng thời gian lúc bây luôn vẫn chưa đừng hãy nên đều cùng theo bằng tại hoặc bởi do nên thế
đây kia ấy đâu mấy bao nhiêu nhớ quên nghĩ hiểu hỏi trả lời gọi điện thoại nhắn tin gửi nhận mở đóng tắt bật
thích yêu thương ghét vui buồn mệt đau khỏe ốm bệnh thuốc bác sĩ viện chân tay đầu mắt lưng cổ bụng ngủ dậy
nghỉ ngồi đứng nằm chạy bước xe đường phố chợ mua bán tiền giá rẻ đắt trường học lớp thầy cô bài sách vở đọc
viết chữ số tên tuổi quê gia đình mẹ bố cha chú dì cậu mợ cháu vợ chồng bé trẻ lớn nhỏ cao thấp dài ngắn
rộng hẹp nóng lạnh mát ấm mưa nắng gió trời đất cây hoa lá quả cơm phở bún cháo canh rau thịt cá trứng gà sữa
trà cà phê bánh kẹo muối đường mắm ngon dở đói khát no máy tính mạng phim nhạc hình ảnh video trang tìm kiếm
lưu tệp công việc văn phòng khách hàng báo cáo họp gặp bàn ghế giường phòng cửa đèn quạt bếp tủ áo quần giày
dép mũ rửa tắm giặt sạch bẩn đẹp xấu tốt đúng sai dễ khó nhanh chậm sớm muộn đủ thiếu thừa hết bắt kết thúc
tiếp tục dừng chờ đợi thử lần nữa cách kiểu loại phần việc chuyện điều câu tiếng việt nam hà nội thành hồ chí
minh đà nẵng nước ngoài quốc thế giới xã hội chính phủ luật quyền khoa toán lý hóa sử địa thể thao bóng đá
trận đấu thắng thua chơi trò ngoại trong giữa cạnh gần xa bên trái phải ngoài dưới quanh khắp mỗi từng cả tất
vài ít hầu đôi cặp chiếc quyển tờ bức con miếng ly bát đĩa đũa thìa dao kéo giấy bút mực màu đỏ xanh vàng trắng
đen tím hồng nâu xám sinh nhật chúc mừng hạnh phúc sức may mắn thành công tạm biệt hẹn yên tâm lo lắng sợ giận
khóc cười hát múa vẽ kể nghe nhìn ngửi nếm chạm cầm nắm ném đẩy kéo mang đưa lấy đặt để thả giữ bỏ thêm bớt chia
sửa hỏng mất tìm đổi thay chọn quyết định đồng ý chối cho phép cấm bảo khuyên nhờ cậy ngay lập tức thường hiếm
bỗng dần càng quá lắm khá hơi thật giả chắc có lẽ dường tuy dù mặc nhờ khiến gây tạo xây dựng phát triển kinh
doanh tế ngân hàng thẻ khoản chuyển hóa đơn hợp đồng ký địa chỉ email mật khẩu đăng nhập thoát trợ lý bệnh nhân
xoay gật nghiêng ngẩng cúi chăn gối điều hòa vệ sinh lau uống gãi ngứa tê mỏi nhức chóng mặt buồn nôn khó thở
"""

_STANDALONE = {"đ": "d", "Đ": "D"}


def plain(text: str) -> str:
    """Bỏ dấu và viết thường."""
    out = unicodedata.normalize("NFD", text.lower())
    return "".join(_STANDALONE.get(ch, ch) for ch in out if not unicodedata.combining(ch))


class WordGuess:
    def __init__(self) -> None:
        seen: Dict[str, int] = {}
        for word in _COMMON.split():
            seen.setdefault(word, len(seen))
        self._rank = seen
        self._plain = {word: plain(word) for word in seen}
        self._used: Dict[str, int] = {}

    def learn(self, word: str) -> None:
        """Từ vừa dùng được đưa lên trước trong lần chạy này."""
        word = word.lower()
        if len(word) < 2 or not word.isalpha() or (word not in self._rank and len(word) > 7):
            return
        self._used[word] = self._used.get(word, 0) + 1
        if word not in self._rank:
            self._rank[word] = len(self._rank)
            self._plain[word] = plain(word)

    def suggest(self, typed: str, limit: int = 5) -> List[str]:
        """Từ bắt đầu bằng phần đang gõ; dấu đã gõ thì phải khớp, chưa gõ thì bỏ qua."""
        low = typed.lower()
        key = plain(low)
        found = []
        for word, rank in self._rank.items():
            if key and not self._plain[word].startswith(key):
                continue
            if any(plain(a) != a and a != b for a, b in zip(low, word)):
                continue
            exact = self._plain[word] == key
            # Mỗi lần dùng kéo từ lên gần đầu hơn, nên ba bốn lần là đủ để đứng trước từ phổ biến.
            used = self._used.get(word, 0)
            found.append((rank / (1 + used * used) - used * 40 - (60 if exact and key else 0), word))
        found.sort()
        words = [w for _, w in found if w != low][:limit]
        if typed[:1].isupper():
            words = [w[:1].upper() + w[1:] for w in words]
        return words
