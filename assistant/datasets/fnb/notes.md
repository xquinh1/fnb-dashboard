# Ghi chú nghiệp vụ: chuỗi nhà hàng F&B (dữ liệu mô phỏng)

## Quan hệ bảng
- orders.branch_id -> branches.branch_id
- order_items.order_id -> orders.order_id
- order_items.item_id -> menu.item_id
- 1 dòng orders = 1 hóa đơn; 1 dòng order_items = 1 món trong hóa đơn (1 hóa đơn có 1-4 món).

## Công thức
- Doanh thu = SUM(order_items.quantity * order_items.unit_price)
- Giá vốn = SUM(order_items.quantity * order_items.unit_cost)
- Lợi nhuận gộp = doanh thu - giá vốn; biên lợi nhuận = lợi nhuận gộp / doanh thu
- Số đơn = COUNT(DISTINCT orders.order_id). Khi đã JOIN với order_items, KHÔNG dùng COUNT(*) vì sẽ đếm số món.
- Giá trị trung bình mỗi đơn (AOV) = doanh thu / số đơn
- Luôn dùng unit_price, unit_cost trong order_items (giá tại thời điểm bán). KHÔNG dùng menu.price, menu.cost để tính doanh thu hay giá vốn.

## Giá trị của các cột phân loại
- orders.channel: 'dine_in' (ăn tại quán), 'takeaway' (mang đi), 'delivery' (giao hàng)
- menu.category: 'Cơm', 'Phở/Bún', 'Mì', 'Khai vị', 'Đồ uống', 'Tráng miệng'
- branches.branch_name: 'Chi nhánh Quận 1' (TP.HCM), 'Chi nhánh Cầu Giấy' (Hà Nội), 'Chi nhánh Hải Châu' (Đà Nẵng).
  Người dùng hay gọi tắt ("Quận 1", "Hà Nội"): lọc bằng ILIKE '%...%' trên branch_name hoặc district.

## Thời gian
- orders.order_time là giờ Việt Nam, kiểu TIMESTAMP không có múi giờ.
- Dữ liệu có khoảng 180 ngày, kết thúc trước ngày nạp dữ liệu. Dữ liệu không cập nhật thêm,
  nên "gần đây", "tháng này", "tuần trước" tính theo MAX(order_time) trong bảng, không theo CURRENT_DATE.
- Giờ mở cửa 8h-21h.

## Từ ngữ
- "món" = menu.item_name; "nhóm món"/"loại món" = menu.category
- "chi nhánh" = branches; "kênh" = orders.channel
- "bán chạy" mà không nói rõ: xếp theo tổng số lượng (SUM(quantity)) và ghi rõ là tính theo số lượng.
