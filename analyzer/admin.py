from django.contrib import admin
from .models import EmailVerificationCode, Feedback, FeedbackComment, Institution, UserProfile


@admin.register(Institution)
class InstitutionAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'domain', 'is_verified', 'is_active', 'created_by_community', 'official_email')
    list_filter = ('is_verified', 'is_active', 'created_by_community')
    search_fields = ('name', 'domain', 'official_email')


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'institution', 'is_email_verified', 'created_at')
    list_filter = ('is_email_verified', 'institution')
    search_fields = ('user__username', 'user__email')


@admin.register(Feedback)
class FeedbackAdmin(admin.ModelAdmin):
    list_display = (
        'tracking_code', 'institution', 'category', 'sentiment',
        'is_public', 'contains_personal_info',
        'ai_accuracy_true', 'ai_consistency_score', 'ai_urgency', 'status', 'created_at',
    )
    list_filter = ('institution', 'sentiment', 'status', 'is_public', 'contains_personal_info', 'ai_urgency')
    search_fields = ('tracking_code', 'text', 'student_email', 'author__username', 'target_url')


@admin.register(FeedbackComment)
class FeedbackCommentAdmin(admin.ModelAdmin):
    list_display = ('feedback', 'user', 'is_official_reply', 'sentiment', 'ai_accuracy_true', 'created_at')
    list_filter = ('is_official_reply', 'sentiment')
    search_fields = ('text', 'user__username', 'feedback__tracking_code')


@admin.register(EmailVerificationCode)
class EmailVerificationCodeAdmin(admin.ModelAdmin):
    list_display = ('email', 'purpose', 'institution', 'code', 'is_used', 'attempts', 'expires_at', 'created_at')
    list_filter = ('purpose', 'is_used')
    search_fields = ('email', 'code')
