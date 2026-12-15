from django.contrib import admin
from .models import EmailVerificationCode, Feedback, FeedbackComment, Institution, UserProfile


@admin.register(Institution)
class InstitutionAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'is_active')
    list_filter = ('is_active',)
    search_fields = ('name',)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'institution', 'is_email_verified', 'created_at')
    list_filter = ('is_email_verified', 'institution')
    search_fields = ('user__username', 'user__email')


@admin.register(Feedback)
class FeedbackAdmin(admin.ModelAdmin):
    list_display = (
        'tracking_code', 'institution', 'category', 'sentiment',
        'ai_accuracy_true', 'ai_consistency_score', 'ai_urgency', 'status', 'created_at',
    )
    list_filter = ('institution', 'sentiment', 'status', 'ai_urgency', 'category')
    search_fields = ('tracking_code', 'text', 'student_email', 'author__username')


@admin.register(FeedbackComment)
class FeedbackCommentAdmin(admin.ModelAdmin):
    list_display = ('feedback', 'user', 'sentiment', 'ai_accuracy_true', 'created_at')
    list_filter = ('sentiment',)
    search_fields = ('text', 'user__username', 'feedback__tracking_code')


@admin.register(EmailVerificationCode)
class EmailVerificationCodeAdmin(admin.ModelAdmin):
    list_display = ('email', 'purpose', 'code', 'is_used', 'attempts', 'expires_at', 'created_at')
    list_filter = ('purpose', 'is_used')
    search_fields = ('email', 'code')
